package api

import (
	"context"
	"encoding/json"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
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

func (s *Server) enqueueNotifications(ctx context.Context, sc scope, at time.Time, batch notificationBatch) error {
	delete(batch, sc.actor.ID)
	if len(batch) == 0 {
		return nil
	}
	ids := make([]int64, 0, len(batch))
	for id := range batch {
		ids = append(ids, id)
	}
	active, err := sc.queries.ActiveNotificationRecipients(ctx, db.ActiveNotificationRecipientsParams{
		OrganisationID: sc.organisationID, RecipientIds: ids,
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
			return strings.Compare(publicID(a.RecordID), publicID(b.RecordID))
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
	return jobs.Enqueue(ctx, s.queue, sc.tx, jobs.WriteNotifications{
		OrganisationID: sc.organisationID, ActorID: sc.actor.ID, CommandID: command, OccurredAt: at, Recipients: recipients,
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

func (s *Server) listNotifications(r *http.Request, sc scope) (response, error) {
	allowed := pagingFields()
	allowed["read"] = queryEnum("true", "false")
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	ctx, p := r.Context(), pageParameters(values)
	var read *bool
	if value, present := values["read"]; present {
		isRead := value == "true"
		read = &isRead
	}
	rows, err := sc.queries.ListNotifications(ctx, db.ListNotificationsParams{
		OrganisationID: sc.organisationID, RecipientMembershipID: sc.actor.ID, Read: read, PageOffset: p.offset, PageLimit: p.limit,
	})
	if err != nil {
		return response{}, err
	}
	total, err := sc.queries.CountNotifications(ctx, db.CountNotificationsParams{
		OrganisationID: sc.organisationID, RecipientMembershipID: sc.actor.ID, Read: read,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]notificationView, 0, len(rows))
	if len(rows) > 0 {
		ids := make([]int64, 0, len(rows))
		for _, row := range rows {
			ids = append(ids, row.Notification.ID)
		}
		events, err := sc.queries.ListNotificationEvents(ctx, db.ListNotificationEventsParams{
			OrganisationID: sc.organisationID, NotificationIds: ids,
		})
		if err != nil {
			return response{}, err
		}
		byNotification := make(map[int64][]notificationEvent, len(rows))
		for _, event := range events {
			byNotification[event.NotificationID] = append(byNotification[event.NotificationID], notificationEvent{
				event.Event, typedReference{event.RecordType, publicID(event.RecordID)}, event.WorkOrderNumber, event.WorkOrderTitle, event.TaskTitle,
			})
		}
		for _, row := range rows {
			n := row.Notification
			var actor any = map[string]string{"type": "worker"}
			if n.ActorMembershipID != nil {
				actor = reference{publicID(*n.ActorMembershipID), *row.ActorName}
			}
			items = append(items, notificationView{recordFields(n.ID, n.CreatedAt, n.UpdatedAt), actor,
				instant(n.EventAt), byNotification[n.ID], nullableInstant(n.ReadAt)})
		}
	}
	return response{status: http.StatusOK, body: page[notificationView]{items, p.offset, p.limit, total}}, nil
}

func (s *Server) markNotifications(r *http.Request, sc scope) (response, error) {
	ctx := r.Context()
	var id *int64
	if r.PathValue("notificationId") != "" {
		value, err := pathID(r, "notificationId")
		if err != nil {
			return response{}, err
		}
		if _, err := visible(sc.queries.GetNotification(ctx, db.GetNotificationParams{
			OrganisationID: sc.organisationID, RecipientMembershipID: sc.actor.ID, ID: value,
		})); err != nil {
			return response{}, err
		}
		id = &value
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	if raw := b.take("read", true); raw != nil {
		var read *bool
		switch err := json.Unmarshal(raw, &read); {
		case err != nil || read == nil:
			b.reject("read", "invalid_type")
		case !*read:
			b.reject("read", "invalid_value")
		}
	}
	if err := b.finish(); err != nil {
		return response{}, err
	}
	if err := sc.queries.MarkNotificationsRead(ctx, db.MarkNotificationsReadParams{
		OrganisationID: sc.organisationID, RecipientMembershipID: sc.actor.ID, ID: id, CommandTime: s.clock.now(),
	}); err != nil {
		return response{}, err
	}
	return response{status: http.StatusNoContent}, nil
}
