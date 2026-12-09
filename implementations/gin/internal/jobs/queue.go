package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/riverqueue/river"
	"github.com/riverqueue/river/riverdriver/riverpgxv5"
	"github.com/riverqueue/river/rivermigrate"
	"github.com/riverqueue/river/rivertype"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/objectstore"
)

const (
	queueSchema  = "wb_queue"
	queueName    = river.QueueDefault
	maxAttempts  = 3
	attemptLimit = 120 * time.Second
)

type Client = river.Client[pgx.Tx]

func NewClient(pool *pgxpool.Pool) (*Client, error) {
	return river.NewClient(riverpgxv5.New(pool), &river.Config{Schema: queueSchema, Logger: queueLogger()})
}

func Enqueue(ctx context.Context, client *Client, tx pgx.Tx, args river.JobArgs) error {
	_, err := client.InsertTx(ctx, tx, args, &river.InsertOpts{Queue: queueName, MaxAttempts: maxAttempts})
	return err
}

type retryDelay struct{}

func (retryDelay) NextRetry(*rivertype.JobRow) time.Time { return time.Now().Add(2 * time.Second) }

func Run(shutdown context.Context, pool *pgxpool.Pool, objects *objectstore.Store, log *slog.Logger, readyPath string, maxWorkers int) (result error) {
	workers := river.NewWorkers()
	river.AddWorker(workers, &notificationWorker{pool: pool})
	river.AddWorker(workers, &deletionWorker{objects: objects})
	river.AddWorker(workers, &reportWorker{pool: pool, objects: objects})

	client, err := river.NewClient(riverpgxv5.New(pool), &river.Config{
		Schema: queueSchema, Workers: workers,
		Queues:                      map[string]river.QueueConfig{queueName: {MaxWorkers: maxWorkers}},
		JobTimeout:                  125 * time.Second,
		RescueStuckJobsAfter:        125 * time.Second,
		SoftStopTimeout:             25 * time.Second,
		DiscardedJobRetentionPeriod: -1,
		RetryPolicy:                 retryDelay{},
		Logger:                      queueLogger(),
	})
	if err != nil {
		return errors.New("could not configure the worker")
	}
	// A configured soft stop detaches running jobs from the fetch context.
	if err := client.Start(shutdown); err != nil {
		return errors.New("could not start the worker")
	}
	defer func() {
		ctx, cancel := context.WithTimeout(context.Background(), 28*time.Second)
		defer cancel()
		if err := client.Stop(ctx); err != nil && result == nil {
			result = errors.New("worker shutdown deadline exceeded")
		}
	}()
	if shutdown.Err() != nil {
		return nil
	}
	if err := markReady(readyPath); err != nil {
		return errors.New("could not publish worker readiness")
	}
	defer os.Remove(readyPath)
	log.Info("worker ready", "queue", queueName)
	reconcileReports(shutdown, pool, log)
	return nil
}

func markReady(path string) error {
	if path == "" {
		return errors.New("worker ready path is required")
	}
	file, err := os.CreateTemp(filepath.Dir(path), ".ready-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

func queueLogger() *slog.Logger {
	return slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{
		Level: slog.LevelInfo,
		ReplaceAttr: func(_ []string, attr slog.Attr) slog.Attr {
			// River can include driver errors and dynamically constructed text.
			// Keep only the level, time and a static operational message.
			switch attr.Key {
			case slog.TimeKey, slog.LevelKey, "component":
				return attr
			case slog.MessageKey:
				return slog.String(slog.MessageKey, "River queue lifecycle event")
			default:
				return slog.Attr{}
			}
		},
	})).With("component", "river")
}

func Migrate(ctx context.Context, pool *pgxpool.Pool) error {
	if _, err := pool.Exec(ctx, "CREATE SCHEMA IF NOT EXISTS "+queueSchema); err != nil {
		return err
	}
	migrator, err := rivermigrate.New(riverpgxv5.New(pool), &rivermigrate.Config{Schema: queueSchema})
	if err != nil {
		return err
	}
	if _, err := migrator.Migrate(ctx, rivermigrate.DirectionUp, nil); err != nil {
		return err
	}
	_, err = pool.Exec(ctx, `
		GRANT USAGE ON SCHEMA wb_queue TO wb_entry;
		GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA wb_queue TO wb_entry;
		GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb_queue TO wb_entry;
	`)
	return err
}

type queueCounts struct {
	Queued           int64 `json:"queued"`
	Running          int64 `json:"running"`
	ScheduledRetries int64 `json:"scheduled_retries"`
	TerminalFailures int64 `json:"terminal_failures"`
}

func Inspect(ctx context.Context, pool *pgxpool.Pool, output io.Writer) error {
	const query = `
		SELECT count(*) FILTER (WHERE j.state IN ('available', 'pending')),
			count(*) FILTER (WHERE j.state = 'running' OR (j.state = 'discarded' AND r.id IS NOT NULL)),
			count(*) FILTER (WHERE j.state IN ('retryable', 'scheduled')),
			count(*) FILTER (WHERE j.state IN ('cancelled', 'discarded'))
		FROM wb_queue.river_job j
		LEFT JOIN public.reports r ON j.kind = 'generate_report' AND j.state = 'discarded'
			AND r.organisation_id = (j.args->>'organisationId')::bigint AND r.id = (j.args->>'reportId')::bigint
			AND r.state IN ('queued', 'running')
		WHERE j.queue = $1 AND j.state NOT IN ('completed');
	`
	var counts queueCounts
	if err := pool.QueryRow(ctx, query, queueName).Scan(
		&counts.Queued, &counts.Running, &counts.ScheduledRetries, &counts.TerminalFailures,
	); err != nil {
		return err
	}
	return json.NewEncoder(output).Encode(map[string]queueCounts{queueName: counts})
}
