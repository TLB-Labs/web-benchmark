package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/riverqueue/river"
	"github.com/riverqueue/river/riverdriver/riverpgxv5"
	"github.com/riverqueue/river/rivermigrate"
	"github.com/riverqueue/river/rivertype"
)

type Job struct {
	Key     string `json:"key"`
	Seconds int    `json:"seconds"`
	Fail    bool   `json:"fail"`
}

func (Job) Kind() string { return "probe" }

type ProbeWorker struct {
	river.WorkerDefaults[Job]
	pool *pgxpool.Pool
}

func (w *ProbeWorker) Work(ctx context.Context, job *river.Job[Job]) error {
	host := os.Getenv("HOSTNAME")
	var attempt int
	if err := w.pool.QueryRow(ctx, "select probe_start($1,$2)", job.Args.Key, host).Scan(&attempt); err != nil {
		return err
	}
	if attempt == 1 && job.Args.Seconds > 0 {
		timer := time.NewTimer(time.Duration(job.Args.Seconds) * time.Second)
		defer timer.Stop()
		select {
		case <-timer.C:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	event := "finish"
	if job.Args.Fail {
		event = "error"
	}
	if _, err := w.pool.Exec(ctx, "select probe_event($1,$2,$3)", job.Args.Key, host, event); err != nil {
		return err
	}
	if job.Args.Fail {
		return errors.New("synthetic failure")
	}
	return nil
}

type twoSecondRetry struct{}

func (twoSecondRetry) NextRetry(*rivertype.JobRow) time.Time {
	return time.Now().Add(2 * time.Second)
}

func durationEnv(key string) time.Duration {
	seconds, err := strconv.Atoi(os.Getenv(key))
	if err != nil {
		log.Fatal(err)
	}
	return time.Duration(seconds) * time.Second
}

func run(ctx context.Context, args []string) error {
	pool, err := pgxpool.New(ctx, os.Getenv("DATABASE_URL"))
	if err != nil {
		return err
	}
	defer pool.Close()
	driver := riverpgxv5.New(pool)
	if args[0] == "setup" {
		migrator, err := rivermigrate.New(driver, nil)
		if err != nil {
			return err
		}
		_, err = migrator.Migrate(ctx, rivermigrate.DirectionUp, nil)
		return err
	}
	if args[0] == "status" {
		var state string
		err := pool.QueryRow(ctx, "select state::text from river_job where args->>'key' = $1", args[1]).Scan(&state)
		fmt.Println(state)
		return err
	}

	workers := river.NewWorkers()
	river.AddWorker(workers, &ProbeWorker{pool: pool})
	config := &river.Config{
		Workers: workers, JobTimeout: durationEnv("EXECUTION_TIMEOUT"),
		RescueStuckJobsAfter: durationEnv("VISIBILITY"), RetryPolicy: twoSecondRetry{},
        SoftStopTimeout: durationEnv("RIVER_SOFT_STOP"),
	}
	if args[0] == "work" {
		config.Queues = map[string]river.QueueConfig{river.QueueDefault: {MaxWorkers: 1}}
	}
	client, err := river.NewClient(driver, config)
	if err != nil {
		return err
	}
	if args[0] == "enqueue" {
		seconds, err := strconv.Atoi(args[2])
		if err != nil {
			return err
		}
		_, err = client.Insert(ctx, Job{args[1], seconds, args[3] == "1"}, &river.InsertOpts{MaxAttempts: 3})
		return err
	}
	shutdown, stop := signal.NotifyContext(ctx, syscall.SIGTERM)
	defer stop()
	if err = client.Start(ctx); err != nil {
		return err
	}
	<-shutdown.Done()
	return client.Stop(ctx)
}

func main() {
	if err := run(context.Background(), os.Args[1:]); err != nil {
		log.Fatal(err)
	}
}
