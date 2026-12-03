package api

import (
	"context"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

var eventOrder = []string{
	"task_unassigned", "task_assigned", "task_blocked", "task_reopened", "work_order_approved",
	"work_order_signed_off", "work_order_sign_off_refused", "work_order_owner_changed",
	"work_order_completed", "work_order_cancelled", "comment_added",
}

type notificationBatch map[int64][]jobs.Event

func (batch notificationBatch) add(event, recordType string, recordID int64, order db.WorkOrder, task *db.Task, recipients ...*int64) {
	snapshot := jobs.Event{Type: event, RecordType: recordType, RecordID: recordID,
		WorkOrderNumber: &order.Number, WorkOrderTitle: &order.Title}
	if task != nil {
		snapshot.TaskTitle = &task.Title
	}
	for _, recipient := range recipients {
		if recipient != nil {
			batch[*recipient] = append(batch[*recipient], snapshot)
		}
	}
}

func (s *server) enqueueNotifications(ctx context.Context, org *organisationScope, at time.Time, batch notificationBatch) error {
	delete(batch, org.actor.ID)
	if len(batch) == 0 {
		return nil
	}
	ids := make([]int64, 0, len(batch))
	for id := range batch {
		ids = append(ids, id)
	}
	active, err := org.queries.ActiveNotificationRecipients(ctx, db.ActiveNotificationRecipientsParams{
		OrganisationID: org.id, RecipientIds: ids,
	})
	if err != nil || len(active) == 0 {
		return err
	}
	recipients := make([]jobs.Recipient, 0, len(active))
	for _, id := range active {
		events := batch[id]
		slices.SortFunc(events, func(a, b jobs.Event) int {
			if rank := slices.Index(eventOrder, a.Type) - slices.Index(eventOrder, b.Type); rank != 0 {
				return rank
			}
			return strings.Compare(decimalID(a.RecordID), decimalID(b.RecordID))
		})
		events = slices.CompactFunc(events, func(a, b jobs.Event) bool {
			return a.Type == b.Type && a.RecordID == b.RecordID
		})
		recipients = append(recipients, jobs.Recipient{MembershipID: id, Events: events})
	}
	command, err := uuid.NewRandom()
	if err != nil {
		return err
	}
	return jobs.Enqueue(ctx, s.queue, org.tx, jobs.WriteNotifications{
		OrganisationID: org.id, ActorID: org.actor.ID, CommandID: command, OccurredAt: at, Recipients: recipients,
	})
}

type notificationView struct {
	record
	Actor      any                 `json:"actor"`
	OccurredAt string              `json:"occurredAt"`
	Events     []notificationEvent `json:"events"`
	ReadAt     *string             `json:"readAt"`
}

type notificationEvent struct {
	Type            string         `json:"type"`
	Record          typedReference `json:"record"`
	WorkOrderNumber *int64         `json:"workOrderNumber"`
	WorkOrderTitle  *string        `json:"workOrderTitle"`
	TaskTitle       *string        `json:"taskTitle"`
}

func (s *server) listNotifications(c *gin.Context, org *organisationScope) (result, error) {
	allowed := paginationRules()
	allowed["read"] = queryEnum("true", "false")
	queryValues, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	ctx, p := c.Request.Context(), readPagination(queryValues)
	var read *bool
	if queryValues.Has("read") {
		value := queryValues.Get("read")
		isRead := value == "true"
		read = &isRead
	}
	rows, err := org.queries.ListNotifications(ctx, db.ListNotificationsParams{
		OrganisationID: org.id, RecipientMembershipID: org.actor.ID, Read: read, PageOffset: p.Offset, PageLimit: p.Limit,
	})
	if err != nil {
		return result{}, err
	}
	total, err := org.queries.CountNotifications(ctx, db.CountNotificationsParams{
		OrganisationID: org.id, RecipientMembershipID: org.actor.ID, Read: read,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]notificationView, 0, len(rows))
	if len(rows) > 0 {
		ids := make([]int64, 0, len(rows))
		for _, row := range rows {
			ids = append(ids, row.Notification.ID)
		}
		events, err := org.queries.ListNotificationEvents(ctx, db.ListNotificationEventsParams{
			OrganisationID: org.id, NotificationIds: ids,
		})
		if err != nil {
			return result{}, err
		}
		byNotification := make(map[int64][]notificationEvent, len(rows))
		for _, event := range events {
			byNotification[event.NotificationID] = append(byNotification[event.NotificationID], notificationEvent{
				event.Event, typedReference{event.RecordType, decimalID(event.RecordID)}, event.WorkOrderNumber, event.WorkOrderTitle, event.TaskTitle,
			})
		}
		for _, row := range rows {
			n := row.Notification
			var actor any = map[string]string{"type": "worker"}
			if n.ActorMembershipID != nil {
				actor = reference{decimalID(*n.ActorMembershipID), *row.ActorName}
			}
			items = append(items, notificationView{recordFields(n.ID, n.CreatedAt, n.UpdatedAt), actor,
				instant(n.EventAt), byNotification[n.ID], nullableInstant(n.ReadAt)})
		}
	}
	return result{status: http.StatusOK, value: page[notificationView]{p, items, total}}, nil
}

func (s *server) markNotifications(c *gin.Context, org *organisationScope) (result, error) {
	ctx := c.Request.Context()
	var id *int64
	if c.Param("notificationId") != "" {
		value, err := pathID(c, "notificationId")
		if err != nil {
			return result{}, err
		}
		if _, err := visible(org.queries.GetNotification(ctx, db.GetNotificationParams{
			OrganisationID: org.id, RecipientMembershipID: org.actor.ID, ID: value,
		})); err != nil {
			return result{}, err
		}
		id = &value
	}
	if err := bindWorkJSON(c, func(b *object) {
		if raw := b.field("read", true); raw != nil {
			switch string(raw) {
			case "true":
			case "false":
				b.reject("read", "invalid_value")
			default:
				b.reject("read", "invalid_type")
			}
		}
	}); err != nil {
		return result{}, err
	}
	if err := org.queries.MarkNotificationsRead(ctx, db.MarkNotificationsReadParams{
		OrganisationID: org.id, RecipientMembershipID: org.actor.ID, ID: id, CommandTime: commandTime(),
	}); err != nil {
		return result{}, err
	}
	return result{status: http.StatusNoContent}, nil
}
