package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"

	"go.laravel.com/console"
	"go.laravel.com/db"
	"go.laravel.com/queue"
)

const Name = "default"

type TerminalHandler func(context.Context, string, json.RawMessage, int) error

// DatabaseDriver retains Laravel's reservation, heartbeat, retry and
// acknowledgement paths. Failer replaces its non-atomic failure settlement.
type DatabaseDriver struct {
	*queue.DatabaseDriver
	database  *db.DB
	settle    TerminalHandler
	readyFile string
	ready     sync.Once
	readyErr  error
}

func NewDatabaseDriver(database *db.DB, readyFile string, settle TerminalHandler) *DatabaseDriver {
	return &DatabaseDriver{
		DatabaseDriver: queue.NewDatabaseDriver(database, "jobs"),
		database:       database, readyFile: readyFile, settle: settle,
	}
}

func (d *DatabaseDriver) Reserve(ctx context.Context, queues []string) (queue.Reserved, error) {
	reserved, err := d.DatabaseDriver.Reserve(ctx, queues)
	if err != nil {
		// The built-in command prints errors returned by Reserve directly.
		return nil, errors.New("could not reserve PostgreSQL job")
	}
	if d.readyFile != "" {
		d.ready.Do(func() { d.readyErr = writeReady(d.readyFile) })
		if d.readyErr != nil {
			return nil, errors.New("could not publish worker readiness")
		}
	}
	if reserved == nil {
		return nil, nil
	}
	return reservation{Reserved: reserved, driver: d}, nil
}

func writeReady(path string) error {
	file, err := os.CreateTemp(filepath.Dir(path), ".ready-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if _, err := file.WriteString("ready\n"); err != nil {
		file.Close()
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

type reservation struct {
	queue.Reserved
	driver *DatabaseDriver
}

var _ queue.Failer = reservation{}

func (r reservation) Delete(ctx context.Context) (bool, error) {
	deleted, err := r.Reserved.Delete(ctx)
	return deleted, settlementError(ctx, err)
}

func (r reservation) Release(ctx context.Context, delay time.Duration) (bool, error) {
	released, err := r.Reserved.Release(ctx, delay)
	return released, settlementError(ctx, err)
}

func (r reservation) Fail(ctx context.Context, _ error) (bool, error) {
	settled, err := r.fail(ctx)
	return settled, settlementError(ctx, err)
}

func settlementError(ctx context.Context, err error) error {
	if err == nil {
		return nil
	}
	if query, ok := errors.AsType[*db.QueryError](err); ok {
		slog.ErrorContext(ctx, "PostgreSQL queue settlement failed", "sqlstate", query.Code)
	}
	// Laravel's command prints settlement errors directly to its console.
	return errors.New("could not settle PostgreSQL job")
}

func (r reservation) fail(ctx context.Context) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()

	tx, err := r.driver.database.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(context.WithoutCancel(ctx))
	ctx = tx.Context(ctx)

	rows, err := db.Table("jobs").WhereEq("queue", r.Queue()).WhereEq("payload", string(r.Payload())).
		WhereEq("attempts", r.Attempts()).WhereNotNull("reserved_at").Delete(ctx)
	if err != nil || rows == 0 {
		return false, err
	}
	if rows != 1 {
		return false, errors.New("ambiguous queue reservation")
	}

	// The public reservation exposes no ID. The pinned v1 envelope names
	// the job and its data. Invalid envelopes still get a durable failure.
	var envelope struct {
		Version int
		ID      string
		Job     string
		Data    json.RawMessage
	}
	if err := json.Unmarshal(r.Payload(), &envelope); err != nil || envelope.Version != 1 {
		envelope.Job, envelope.Data = "", nil
	}
	if len(envelope.ID) == 0 || len(envelope.ID) > 36 {
		envelope.ID = string(queue.NewID())
	}
	if err := db.Table("failed_jobs").Insert(ctx, db.Values{
		"job_id": envelope.ID, "connection": "database", "queue": r.Queue(),
		"payload": string(r.Payload()), "error": "job exhausted its attempt budget", "failed_at": time.Now().UTC(),
	}); err != nil {
		return false, err
	}
	if err := r.driver.settle(ctx, envelope.Job, envelope.Data, r.Attempts()); err != nil {
		return false, err
	}
	if err := tx.Commit(ctx); err != nil {
		return false, err
	}
	return true, nil
}

type Inspect struct{}

func (Inspect) Name() string        { return "queue:inspect" }
func (Inspect) Description() string { return "Print PostgreSQL queue counts as JSON" }

func (Inspect) Run(ctx context.Context, c *console.Console) error {
	var counts struct {
		Queued           int64 `json:"queued"`
		Running          int64 `json:"running"`
		ScheduledRetries int64 `json:"scheduled_retries"`
		TerminalFailures int64 `json:"terminal_failures"`
	}
	err := db.SelectOneInto(ctx, &counts, `
		SELECT
			count(*) FILTER (WHERE reserved_at <= ts - interval '60 seconds'
				OR (reserved_at IS NULL AND available_at <= ts)) AS queued,
			count(*) FILTER (WHERE reserved_at > ts - interval '60 seconds') AS running,
			count(*) FILTER (WHERE reserved_at IS NULL AND available_at > ts) AS scheduled_retries,
			(SELECT count(*) FROM failed_jobs WHERE queue = ?) AS terminal_failures
		FROM jobs CROSS JOIN (SELECT now() AT TIME ZONE 'UTC' AS ts) AS queue_clock
		WHERE queue = ?`, Name, Name)
	if err != nil {
		return errors.New("could not inspect PostgreSQL queue")
	}
	data, err := json.Marshal(map[string]any{Name: counts})
	if err != nil {
		return err
	}
	c.Line(string(data))
	return nil
}

// LockAttempt checks the live queue lease and fences report publication
// against another worker claiming the same job while the transaction commits.
func LockAttempt(ctx context.Context, attempt *queue.Attempt) error {
	_, err := db.Table("jobs").Select("id").WhereEq("queue", attempt.Queue()).
		WhereRaw("payload::jsonb->>'id' = ?", string(attempt.ID())).
		WhereEq("attempts", attempt.Number()).
		WhereRaw("reserved_at > (clock_timestamp() AT TIME ZONE 'UTC') - interval '60 seconds'").
		LockForUpdate().First[struct{ ID int64 }](ctx)
	return err
}
