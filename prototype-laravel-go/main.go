package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strconv"
	"time"

	"go.laravel.com"
	"go.laravel.com/config"
	"go.laravel.com/db"
	"go.laravel.com/db/postgres"
	"go.laravel.com/queue"
)

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(args []string) error {
	ctx := context.Background()
	if args[0] == "storage" {
		return storageProbe(ctx, args[1])
	}
	cfg := config.Default()
	cfg.Database.URL = os.Getenv("DATABASE_URL")
	cfg.Queue.Default = "database"
	database, err := db.Open(db.Config{URL: cfg.Database.URL, Init: []string{"SET TIME ZONE 'UTC'"}}, postgres.Driver)
	if err != nil {
		return err
	}
	defer database.Close()
	options := laravel.Options{
		Config: cfg, DB: database, Jobs: []any{Job{}},
		Migrations: []db.Migration{{Name: "2026_12_03_000001_queue", Run: queue.CreateTables}},
	}
	if os.Getenv("ATOMIC_FAILER") == "1" {
		options.QueueConnections = map[string]queue.Connection{
			"database": {Driver: atomicDriver{queue.NewDatabaseDriver(database, "jobs"), database}, Queue: "default"},
		}
	}
	app, err := laravel.New(options)
	if err != nil {
		return err
	}
	defer app.Close()
	ctx = app.Context(ctx)
	switch args[0] {
	case "dispatch":
		report, err := strconv.ParseInt(args[3], 10, 64)
		if err != nil {
			return err
		}
		delay, err := time.ParseDuration(args[5])
		if err != nil {
			return err
		}
		job := Job{Kind: args[2], ReportID: report, Label: args[4], DelayMilliseconds: delay.Milliseconds(), PauseAfterEffect: len(args) > 6}
		id, err := queue.From(ctx).OnQueue(args[1]).Dispatch(ctx, job)
		if err == nil {
			fmt.Println(id)
		}
		return err
	case "schema":
		return schemaProbe(ctx, args[1])
	default:
		return app.Run(ctx)
	}
}

func trace(event, label string, fields map[string]any) {
	fields["event"] = event
	fields["label"] = label
	fields["at"] = float64(time.Now().UnixNano()) / 1e9
	line, err := json.Marshal(fields)
	if err != nil {
		panic(err)
	}
	fmt.Println("PROBE", string(line))
}
