package jobs

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/riverqueue/river"
	"github.com/riverqueue/river/riverdriver/riverpgxv5"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

type WriteNotifications struct {
	OrganisationID int64       `json:"organisationId"`
	ActorID        int64       `json:"actorId"`
	CommandID      uuid.UUID   `json:"commandId"`
	OccurredAt     time.Time   `json:"occurredAt"`
	Recipients     []Recipient `json:"recipients"`
}

func (WriteNotifications) Kind() string { return "write_notifications" }

type Recipient struct {
	MembershipID int64   `json:"membershipId"`
	Events       []Event `json:"events"`
}

type Event struct {
	Type            string  `json:"type"`
	RecordType      string  `json:"recordType"`
	RecordID        int64   `json:"recordId"`
	WorkOrderNumber *int64  `json:"workOrderNumber,omitempty"`
	WorkOrderTitle  *string `json:"workOrderTitle,omitempty"`
	TaskTitle       *string `json:"taskTitle,omitempty"`
}

type notificationWorker struct {
	river.WorkerDefaults[WriteNotifications]
	pool *pgxpool.Pool
}

func (*notificationWorker) Timeout(*river.Job[WriteNotifications]) time.Duration { return attemptLimit }

func (w *notificationWorker) Work(ctx context.Context, job *river.Job[WriteNotifications]) error {
	args := job.Args
	err := pgx.BeginFunc(ctx, w.pool, func(tx pgx.Tx) error {
		if err := boundTransaction(ctx, tx); err != nil {
			return err
		}
		q := db.New(tx)
		for _, recipient := range args.Recipients {
			err := writeNotification(ctx, q, db.CreateNotificationParams{
				OrganisationID: args.OrganisationID, RecipientMembershipID: recipient.MembershipID,
				ActorType: "membership", ActorMembershipID: &args.ActorID,
				CommandID: pgtype.UUID{Bytes: args.CommandID, Valid: true}, EventAt: args.OccurredAt,
			}, recipient.Events)
			if err != nil {
				return err
			}
		}
		return complete(ctx, tx, job)
	})
	if err != nil {
		return errors.New("could not deliver the notification batch")
	}
	return nil
}

func writeNotification(ctx context.Context, q *db.Queries, args db.CreateNotificationParams, events []Event) error {
	id, err := q.CreateNotification(ctx, args)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	for index, event := range events {
		if err := q.CreateNotificationEvent(ctx, db.CreateNotificationEventParams{
			OrganisationID: args.OrganisationID, NotificationID: id, Position: int32(index + 1),
			Event: event.Type, RecordType: event.RecordType, RecordID: event.RecordID,
			WorkOrderNumber: event.WorkOrderNumber, WorkOrderTitle: event.WorkOrderTitle, TaskTitle: event.TaskTitle,
		}); err != nil {
			return err
		}
	}
	return nil
}

func complete[T river.JobArgs](ctx context.Context, tx pgx.Tx, job *river.Job[T]) error {
	updated, err := river.JobCompleteTx[*riverpgxv5.Driver](ctx, tx, job)
	if err != nil {
		return err
	}
	if updated.State != "completed" || updated.Attempt != job.Attempt {
		return errors.New("job reservation changed before completion")
	}
	return ctx.Err()
}

func boundTransaction(ctx context.Context, tx pgx.Tx) error {
	deadline, ok := ctx.Deadline()
	if !ok {
		return errors.New("transaction requires a deadline")
	}
	ms := time.Until(deadline).Milliseconds()
	if ms < 1 {
		return context.DeadlineExceeded
	}
	_, err := tx.Exec(ctx, "SELECT set_config('transaction_timeout', $1, true)", strconv.FormatInt(ms, 10)+"ms")
	return err
}
