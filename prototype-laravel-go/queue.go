package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"go.laravel.com/db"
	"go.laravel.com/queue"
)

type Job struct {
	Kind              string
	ReportID          int64
	Label             string
	DelayMilliseconds int64
	PauseAfterEffect  bool
}

func (Job) JobOptions() queue.Options {
	return queue.Options{Tries: 3, Backoff: []time.Duration{2 * time.Second}, Timeout: 120 * time.Second}
}

func (j Job) Handle(ctx context.Context) error {
	a := queue.AttemptOf(ctx)
	attempt := a.Number()
	fields := func() map[string]any { return map[string]any{"attempt": attempt, "job": a.ID()} }
	trace("start", j.Label, fields())
	if j.Kind == "report" {
		result, err := db.From(ctx).Exec(ctx, `UPDATE reports SET state = 'running', attempt_number = $2
			WHERE id = $1 AND state IN ('queued','running') AND attempt_number < $2`, j.ReportID, attempt)
		if err != nil {
			return err
		}
		rows, err := result.RowsAffected()
		if err != nil {
			return err
		}
		if rows == 0 {
			var current struct{ State string }
			err := db.From(ctx).SelectOneInto(ctx, &current, "SELECT state FROM reports WHERE id = $1", j.ReportID)
			if err != nil {
				return err
			}
			if current.State != "failed" && current.State != "ready" {
				return errors.New("report attempt no longer owns the report")
			}
			alreadyTerminal := fields()
			alreadyTerminal["changed"] = false
			trace("after_effect", j.Label, alreadyTerminal)
			return nil
		}
		trace("claimed", j.Label, fields())
	}
	if j.Kind == "error" {
		return errors.New("synthetic report generation error")
	}
	if j.DelayMilliseconds > 0 && (!j.PauseAfterEffect || attempt == 1) {
		select {
		case <-time.After(time.Duration(j.DelayMilliseconds) * time.Millisecond):
		case <-ctx.Done():
			trace("timeout", j.Label, fields())
			return ctx.Err()
		}
	}

	var published bool
	var err error
	switch j.Kind {
	case "report":
		err = j.publish(ctx, a)
		published = err == nil
	case "notifications":
		result, writeErr := db.From(ctx).Exec(ctx, `
			WITH inserted AS (
				INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type, event_at)
				SELECT 10, CAST($1 AS uuid), id, 'worker', clock_timestamp()
				FROM memberships WHERE organisation_id = 10 AND id IN (100,101)
				ON CONFLICT (organisation_id, command_id, recipient_membership_id) DO NOTHING
				RETURNING organisation_id, id
			)
			INSERT INTO notification_events (organisation_id, notification_id, position, event, record_type, record_id)
			SELECT organisation_id, id, position, 'task_changed', 'task', 42
			FROM inserted CROSS JOIN (VALUES (1), (2)) AS events(position)`, string(a.ID()))
		err = writeErr
		if err == nil {
			rows, countErr := result.RowsAffected()
			err, published = countErr, rows > 0
		}
	case "delete":
		err = deleteObject(ctx, j.Label)
		published = err == nil
	}
	if err != nil {
		return err
	}
	f := fields()
	f["changed"] = published
	trace("after_effect", j.Label, f)
	if j.PauseAfterEffect && attempt == 1 {
		<-ctx.Done()
		return ctx.Err()
	}
	return nil
}

// With the stock queue this hook runs after reservation deletion and the
// failed_jobs insert. The atomic path has already made this update by then.
func (j Job) Failed(ctx context.Context, _ error) error {
	return db.Transaction(ctx, func(ctx context.Context) error {
		return j.markFailed(db.From(ctx), ctx, queue.AttemptOf(ctx).Number())
	})
}

func (j Job) publish(ctx context.Context, a *queue.Attempt) error {
	return db.Transaction(ctx, func(ctx context.Context) error {
		conn := db.From(ctx)
		var reservation struct{ ID int64 }
		err := conn.SelectOneInto(ctx, &reservation, `SELECT id FROM jobs
			WHERE queue = $1 AND payload::jsonb->>'id' = $2 AND attempts = $3
			AND reserved_at > (clock_timestamp() AT TIME ZONE 'UTC') - interval '60 seconds'
			FOR UPDATE`, a.Queue(), string(a.ID()), a.Number())
		if db.IsNotFound(err) {
			return errors.New("report attempt no longer owns an active reservation")
		}
		if err != nil {
			return err
		}
		// Acquire the Report lock before checking the wall deadline in the write.
		var locked struct{ ID int64 }
		if err := conn.SelectOneInto(ctx, &locked, "SELECT id FROM reports WHERE id = $1 FOR UPDATE", j.ReportID); err != nil {
			return err
		}
		deadline, _ := ctx.Deadline()
		result, err := conn.Exec(ctx, `
			WITH changed AS (
				UPDATE reports SET state = 'ready', object_key = $3, finished_at = clock_timestamp(), updated_at = clock_timestamp()
				WHERE id = $1 AND state = 'running' AND attempt_number = $2 AND clock_timestamp() < $4
				RETURNING *
			)
			INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type, report_id, event_at)
			SELECT organisation_id, gen_random_uuid(), requester_membership_id, 'worker', id, finished_at FROM changed`,
			j.ReportID, a.Number(), fmt.Sprintf("prototype-report/%d/%d.csv", j.ReportID, a.Number()), deadline)
		if err != nil {
			return err
		}
		rows, err := result.RowsAffected()
		if err == nil && rows != 1 {
			return errors.New("report attempt was superseded or exceeded its deadline")
		}
		return err
	})
}

func (j Job) markFailed(conn *db.DB, ctx context.Context, attempts int) error {
	if j.ReportID == 0 {
		return nil
	}
	_, err := conn.Exec(ctx, `
		WITH changed AS (
			UPDATE reports SET state = 'failed', finished_at = clock_timestamp(), updated_at = clock_timestamp(), failure_code = 'generation_failed'
			WHERE id = $1 AND state IN ('queued','running') AND attempt_number <= $2
			RETURNING *
		)
		INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type, report_id, event_at)
		SELECT organisation_id, gen_random_uuid(), requester_membership_id, 'worker', id, finished_at FROM changed`,
		j.ReportID, min(attempts, 3))
	return err
}

// Retain Laravel's reservation, renewal, retry and success paths. Its public
// Reserved interface exposes payload, queue and attempt, but no backing row ID.
type atomicDriver struct {
	*queue.DatabaseDriver
	database *db.DB
}

func (d atomicDriver) Reserve(ctx context.Context, queues []string) (queue.Reserved, error) {
	job, err := d.DatabaseDriver.Reserve(ctx, queues)
	if job == nil || err != nil {
		return job, err
	}
	return atomicReservation{Reserved: job, database: d.database}, nil
}

type atomicReservation struct {
	queue.Reserved
	database *db.DB
}

var _ queue.Failer = atomicReservation{}

func (r atomicReservation) Fail(ctx context.Context, cause error) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	tx, err := r.database.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(context.WithoutCancel(ctx))

	result, err := tx.Exec(ctx, `DELETE FROM jobs
		WHERE queue = $1 AND payload = $2 AND attempts = $3 AND reserved_at IS NOT NULL`,
		r.Queue(), string(r.Payload()), r.Attempts())
	if err != nil {
		return false, err
	}
	rows, err := result.RowsAffected()
	if err != nil || rows == 0 {
		return false, err
	}
	if rows != 1 {
		return false, fmt.Errorf("ambiguous active reservation: %d rows", rows)
	}

	// This narrow adapter is pinned to the v0.1.1 envelope. A malformed
	// envelope still gets a durable queue failure.
	var envelope struct {
		Version int    `json:"version"`
		ID      string `json:"id"`
		Data    Job    `json:"data"`
	}
	decodeErr := json.Unmarshal(r.Payload(), &envelope)
	if decodeErr != nil || envelope.Version != 1 {
		envelope.Data = Job{}
	}
	if len(envelope.ID) == 0 || len(envelope.ID) > 36 {
		envelope.ID = string(queue.NewID())
	}
	_, err = tx.Exec(ctx, `INSERT INTO failed_jobs (job_id, connection, queue, payload, error, failed_at)
		VALUES ($1, 'database', $2, $3, $4, clock_timestamp() AT TIME ZONE 'UTC')`,
		envelope.ID, r.Queue(), string(r.Payload()), cause.Error())
	if err != nil {
		return false, err
	}
	if err := envelope.Data.markFailed(tx, ctx, r.Attempts()); err != nil {
		return false, err
	}
	if err := tx.Commit(ctx); err != nil {
		return false, err
	}
	trace("atomic_failure_committed", envelope.Data.Label, map[string]any{"attempt": r.Attempts(), "job": envelope.ID})
	return true, nil
}
