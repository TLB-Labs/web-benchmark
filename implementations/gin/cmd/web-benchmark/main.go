package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"runtime/debug"
	"strconv"
	"syscall"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/api"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/clock"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/objectstore"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/jackc/pgx/v5/stdlib"
	"github.com/pressly/goose/v3"
	"github.com/riverqueue/river"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if err := run(logger, os.Args[1:]); err != nil {
		logger.Error("entry stopped with an error", "reason", err.Error())
		os.Exit(1)
	}
}

func run(logger *slog.Logger, args []string) error {
	if len(args) != 1 {
		return errors.New("expected one command: serve, work, inspect or bookkeeping")
	}
	dsn := os.Getenv("WB_DATABASE_URL")
	if dsn == "" {
		return errors.New("missing WB_DATABASE_URL")
	}
	switch args[0] {
	case "serve":
		return serve(logger, dsn)
	case "work":
		return work(logger, dsn)
	case "inspect":
		return inspect(dsn)
	case "bookkeeping":
		return initialiseLedger(dsn)
	default:
		return errors.New("expected one command: serve, work, inspect or bookkeeping")
	}
}

func serve(logger *slog.Logger, dsn string) error {
	host := os.Getenv("WB_LISTEN_HOST")
	if !net.ParseIP(host).IsLoopback() {
		return errors.New("WB_LISTEN_HOST must be a loopback address")
	}
	port, err := positiveSetting("WB_LISTEN_PORT", 65535)
	if err != nil {
		return err
	}
	connections, err := positiveSetting("PG_MAX_CONNS", 90)
	if err != nil {
		return err
	}
	bcryptConcurrency, err := positiveSetting("BCRYPT_CONCURRENCY", 64)
	if err != nil {
		return err
	}

	ctx, stopSignals := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stopSignals()
	pool, err := openPool(ctx, dsn, int32(connections))
	if err != nil {
		return err
	}
	defer pool.Close()

	queue, err := jobs.NewClient(pool)
	if err != nil {
		return errors.New("could not initialise the job producer")
	}
	objects, err := objectstore.FromEnvironment()
	if err != nil {
		return err
	}

	zones, err := os.ReadFile("/app/time-zones.txt")
	if err != nil {
		return errors.New("could not open the time-zone inventory")
	}
	businessClock, err := clock.New(os.Getenv("WB_BUSINESS_NOW"))
	if err != nil {
		return errors.New("invalid WB_BUSINESS_NOW")
	}
	router, err := api.New(pool, logger, string(zones), bcryptConcurrency, businessClock, queue, objects)
	if err != nil {
		return errors.New("could not initialise the Gin router")
	}

	server := &http.Server{
		Addr:              net.JoinHostPort(host, strconv.Itoa(port)),
		Handler:           router,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       10 * time.Second,
		WriteTimeout:      10 * time.Second,
		IdleTimeout:       60 * time.Second,
		MaxHeaderBytes:    32 * 1024,
		ErrorLog:          slog.NewLogLogger(logger.Handler(), slog.LevelError),
	}
	listener, err := net.Listen("tcp", server.Addr)
	if err != nil {
		return errors.New("could not bind the HTTP listener")
	}
	logger.Info("serving HTTP", "address", listener.Addr().String(),
		"gomaxprocs", runtime.GOMAXPROCS(0), "gomemlimit_bytes", debug.SetMemoryLimit(-1),
		"postgres_max_connections", pool.Config().MaxConns, "bcrypt_concurrency", bcryptConcurrency)

	stopped := make(chan error, 1)
	go func() { stopped <- server.Serve(listener) }()
	select {
	case err := <-stopped:
		if !errors.Is(err, http.ErrServerClosed) {
			return errors.New("HTTP listener failed")
		}
	case <-ctx.Done():
		stopSignals()
		deadline, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := server.Shutdown(deadline); err != nil {
			_ = server.Close()
			return errors.New("HTTP shutdown deadline elapsed")
		}
	}
	logger.Info("HTTP listener stopped")
	return nil
}

func work(log *slog.Logger, databaseURL string) error {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	pool, err := openPool(ctx, databaseURL, 6)
	if err != nil {
		return err
	}
	// The foreground process exits after River's bounded stop. Closing an
	// occupied pool would wait for its last borrowed connection.
	objects, err := objectstore.FromEnvironment()
	if err != nil {
		return err
	}
	maxWorkers := 1
	if _, configured := os.LookupEnv("RIVER_MAX_WORKERS"); configured {
		maxWorkers, err = positiveSetting("RIVER_MAX_WORKERS", river.QueueNumWorkersMax)
		if err != nil {
			return err
		}
	}
	queue := river.QueueConfig{MaxWorkers: maxWorkers}
	if value := os.Getenv("RIVER_FETCH_COOLDOWN"); value != "" {
		queue.FetchCooldown, err = time.ParseDuration(value)
		if err != nil || queue.FetchCooldown <= 0 {
			return errors.New("RIVER_FETCH_COOLDOWN must be a positive duration")
		}
	}
	return jobs.Run(ctx, pool, objects, log, os.Getenv("WB_WORKER_READY_FILE"), queue)
}

func inspect(databaseURL string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pool, err := openPool(ctx, databaseURL, 1)
	if err != nil {
		return err
	}
	defer pool.Close()
	if err := jobs.Inspect(ctx, pool, os.Stdout); err != nil {
		return errors.New("could not inspect the queue")
	}
	return nil
}

func positiveSetting(key string, maximum int) (int, error) {
	value, err := strconv.Atoi(os.Getenv(key))
	if err != nil || value < 1 || value > maximum {
		return 0, fmt.Errorf("%s must be a positive integer up to %d", key, maximum)
	}
	return value, nil
}

func openPool(ctx context.Context, dsn string, connections int32) (*pgxpool.Pool, error) {
	config, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, errors.New("invalid database configuration")
	}
	config.ConnConfig.ConnectTimeout = 2 * time.Second
	config.ConnConfig.RuntimeParams["timezone"] = "UTC"
	config.MaxConns = connections
	config.MinConns, config.MinIdleConns = 0, 0
	config.MaxConnLifetime = time.Hour
	config.MaxConnLifetimeJitter = 5 * time.Minute
	config.MaxConnIdleTime = 30 * time.Minute
	config.HealthCheckPeriod = time.Minute
	pool, err := pgxpool.NewWithConfig(ctx, config)
	if err != nil {
		return nil, errors.New("could not open the database pool")
	}
	return pool, nil
}

func initialiseLedger(dsn string) error {
	config, err := pgx.ParseConfig(dsn)
	if err != nil {
		return errors.New("invalid bookkeeping database configuration")
	}
	config.ConnectTimeout = 2 * time.Second
	connection := stdlib.OpenDB(*config)
	defer connection.Close()
	connection.SetMaxOpenConns(1)

	// The platform has already applied the canonical DDL.
	if err := goose.SetDialect("postgres"); err != nil {
		return errors.New("could not configure Goose")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	version, err := goose.EnsureDBVersionContext(ctx, connection)
	if err != nil || version != 0 {
		return errors.New("could not verify the version-zero Goose ledger")
	}
	pool, err := openPool(ctx, dsn, 1)
	if err != nil {
		return err
	}
	defer pool.Close()
	if err := jobs.Migrate(ctx, pool); err != nil {
		return errors.New("could not initialise River bookkeeping")
	}
	return nil
}
