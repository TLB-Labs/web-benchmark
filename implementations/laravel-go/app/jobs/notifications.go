package jobs

import (
	"cmp"
	"context"
	"slices"
	"strconv"
	"time"

	"go.laravel.com/db"
	"go.laravel.com/queue"
)

type Event struct {
	Type, RecordType          string
	RecordID                  int64
	WorkOrderNumber           *int64
	WorkOrderTitle, TaskTitle *string
}

type Recipient struct {
	ID     int64
	Events []Event
}

type WriteNotifications struct {
	OrganisationID, ActorID int64
	OccurredAt              time.Time
	Recipients              []Recipient
}

func (WriteNotifications) JobOptions() queue.Options { return Options() }

func (j WriteNotifications) Handle(ctx context.Context) error {
	return db.Transaction(ctx, func(ctx context.Context) error {
		commandID := string(queue.AttemptOf(ctx).ID())
		now := time.Now().UTC()
		for _, recipient := range j.Recipients {
			if err := writeNotification(ctx, j.OrganisationID, recipient.ID, commandID,
				&j.ActorID, nil, j.OccurredAt, now, recipient.Events); err != nil {
				return err
			}
		}
		return nil
	})
}

func ReportNotification(ctx context.Context, orgID, recipientID, reportID int64, state string, now time.Time) error {
	return writeNotification(ctx, orgID, recipientID, string(queue.NewID()), nil, &reportID,
		now, now, []Event{{Type: "report_" + state, RecordType: "report", RecordID: reportID}})
}

func writeNotification(ctx context.Context, orgID, recipientID int64, commandID string, actorID, reportID *int64,
	occurred, now time.Time, events []Event) error {
	actorType := "membership"
	if actorID == nil {
		actorType = "worker"
	}
	// The uniqueness check is the idempotency boundary, including replay
	// after an effect committed and the queue acknowledgement was lost.
	var inserted struct{ ID int64 }
	err := db.From(ctx).SelectOneInto(ctx, &inserted, `
		INSERT INTO notifications
			(organisation_id, recipient_membership_id, command_id, actor_type, actor_membership_id, report_id, event_at, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT DO NOTHING RETURNING id`,
		orgID, recipientID, commandID, actorType, actorID, reportID, occurred, now, now)
	if db.IsNotFound(err) {
		return nil
	}
	if err != nil {
		return err
	}
	for index, event := range events {
		if err := db.Table("notification_events").Insert(ctx, db.Values{
			"organisation_id": orgID, "notification_id": inserted.ID, "position": index + 1,
			"event": event.Type, "record_type": event.RecordType, "record_id": event.RecordID,
			"work_order_number": event.WorkOrderNumber, "work_order_title": event.WorkOrderTitle, "task_title": event.TaskTitle,
			"created_at": now, "updated_at": now,
		}); err != nil {
			return err
		}
	}
	return nil
}

var eventOrder = []string{
	"task_unassigned", "task_assigned", "task_blocked", "task_reopened", "work_order_approved",
	"work_order_signed_off", "work_order_sign_off_refused", "work_order_owner_changed",
	"work_order_completed", "work_order_cancelled", "comment_added",
}

// Notify captures the active recipients while the command owns the
// organisation write lock. Only the committed command dispatches the batch.
func Notify(ctx context.Context, orgID, actorID int64, now time.Time, candidates map[int64][]Event) error {
	delete(candidates, actorID)
	if len(candidates) == 0 {
		return nil
	}
	ids := make([]int64, 0, len(candidates))
	for id := range candidates {
		ids = append(ids, id)
	}
	active, err := db.Table("memberships").WhereEq("organisation_id", orgID).WhereEq("state", "active").
		WhereRaw("id = ANY(CAST(? AS bigint[]))", ids).OrderBy("id").Pluck[int64](ctx, "id")
	if err != nil {
		return err
	}
	if len(active) == 0 {
		return nil
	}
	job := WriteNotifications{OrganisationID: orgID, ActorID: actorID, OccurredAt: now}
	for _, id := range active {
		events := candidates[id]
		slices.SortFunc(events, func(a, b Event) int {
			return cmp.Or(cmp.Compare(slices.Index(eventOrder, a.Type), slices.Index(eventOrder, b.Type)),
				cmp.Compare(strconv.FormatInt(a.RecordID, 10), strconv.FormatInt(b.RecordID, 10)))
		})
		events = slices.CompactFunc(events, func(a, b Event) bool {
			return a.Type == b.Type && a.RecordType == b.RecordType && a.RecordID == b.RecordID
		})
		job.Recipients = append(job.Recipients, Recipient{ID: id, Events: events})
	}
	return Dispatch(ctx, job)
}
