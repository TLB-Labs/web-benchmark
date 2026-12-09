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

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/jackc/pgx/v5/stdlib"
	"github.com/pressly/goose/v3"
	"github.com/riverqueue/river"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/api"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/objectstore"
)

const (
	readHeaderTimeout = 5 * time.Second
	readTimeout       = 10 * time.Second
	writeTimeout      = 10 * time.Second
	idleTimeout       = 60 * time.Second
	shutdownTimeout   = 20 * time.Second
	connectTimeout    = 2 * time.Second
)

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if err := run(log, os.Args[1:]); err != nil {
		log.Error("process failed", "reason", err.Error())
		os.Exit(1)
	}
}

func run(log *slog.Logger, args []string) error {
	if len(args) != 1 {
		return errors.New("expected serve, work, inspect or bookkeeping")
	}
	url := os.Getenv("WB_DATABASE_URL")
	if url == "" {
		return errors.New("WB_DATABASE_URL is required")
	}
	switch args[0] {
	case "serve":
		return serve(log, url)
	case "bookkeeping":
		return bookkeeping(url)
	case "work":
		return work(log, url)
	case "inspect":
		return inspect(url)
	default:
		return errors.New("expected serve, work, inspect or bookkeeping")
	}
}

func serve(log *slog.Logger, databaseURL string) error {
	port, err := positiveEnv("WB_LISTEN_PORT", 65535)
	if err != nil {
		return err
	}
	host := os.Getenv("WB_LISTEN_HOST")
	if ip := net.ParseIP(host); ip == nil || !ip.IsLoopback() {
		return errors.New("WB_LISTEN_HOST must be a loopback address")
	}
	maxConnections, err := positiveEnv("PG_MAX_CONNS", 90)
	if err != nil {
		return err
	}
	passwordConcurrency, err := positiveEnv("BCRYPT_CONCURRENCY", 64)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	pool, err := openPool(ctx, databaseURL, maxConnections)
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

	zoneInventory, err := os.ReadFile("/app/time-zones.txt")
	if err != nil {
		return errors.New("could not read the time zone inventory")
	}
	clock, err := api.NewClock(os.Getenv("WB_BUSINESS_NOW"))
	if err != nil {
		return errors.New("invalid WB_BUSINESS_NOW")
	}
	handler, err := api.New(pool, log, string(zoneInventory), passwordConcurrency, clock, queue, objects)
	if err != nil {
		return errors.New("could not initialise the HTTP handler")
	}
	server := &http.Server{
		Addr:              net.JoinHostPort(host, strconv.Itoa(port)),
		Handler:           handler,
		ReadHeaderTimeout: readHeaderTimeout,
		ReadTimeout:       readTimeout,
		WriteTimeout:      writeTimeout,
		IdleTimeout:       idleTimeout,
		MaxHeaderBytes:    32 * 1024,
		ErrorLog:          slog.NewLogLogger(log.Handler(), slog.LevelError),
	}
	listener, err := net.Listen("tcp", server.Addr)
	if err != nil {
		return errors.New("could not open the HTTP listener")
	}
	log.Info("HTTP listener ready", "address", server.Addr, "gomaxprocs", runtime.GOMAXPROCS(0),
		"gomemlimit_bytes", debug.SetMemoryLimit(-1), "postgres_max_connections", maxConnections,
		"bcrypt_concurrency", passwordConcurrency)

	finished := make(chan error, 1)
	go func() { finished <- server.Serve(listener) }()
	select {
	case err := <-finished:
		if !errors.Is(err, http.ErrServerClosed) {
			return errors.New("HTTP listener failed")
		}
	case <-ctx.Done():
		stop()
		deadline, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		if err := server.Shutdown(deadline); err != nil {
			_ = server.Close()
			return errors.New("HTTP shutdown deadline exceeded")
		}
	}
	log.Info("HTTP listener stopped")
	return nil
}

func openPool(ctx context.Context, databaseURL string, maxConnections int) (*pgxpool.Pool, error) {
	config, err := pgxpool.ParseConfig(databaseURL)
	if err != nil {
		return nil, errors.New("invalid database configuration")
	}
	config.MaxConns = int32(maxConnections)
	config.MinConns = 0
	config.MinIdleConns = 0
	config.MaxConnLifetime = time.Hour
	config.MaxConnLifetimeJitter = 5 * time.Minute
	config.MaxConnIdleTime = 30 * time.Minute
	config.HealthCheckPeriod = time.Minute
	config.ConnConfig.ConnectTimeout = connectTimeout
	config.ConnConfig.RuntimeParams["timezone"] = "UTC"
	pool, err := pgxpool.NewWithConfig(ctx, config)
	if err != nil {
		return nil, errors.New("could not initialise the database pool")
	}
	return pool, nil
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
		maxWorkers, err = positiveEnv("RIVER_MAX_WORKERS", river.QueueNumWorkersMax)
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

func positiveEnv(key string, maximum int) (int, error) {
	value, err := strconv.Atoi(os.Getenv(key))
	if err != nil || value < 1 || value > maximum {
		return 0, fmt.Errorf("%s must be a positive integer up to %d", key, maximum)
	}
	return value, nil
}

func bookkeeping(databaseURL string) error {
	config, err := pgx.ParseConfig(databaseURL)
	if err != nil {
		return errors.New("invalid bookkeeping database configuration")
	}
	config.ConnectTimeout = connectTimeout
	database := stdlib.OpenDB(*config)
	defer database.Close()
	database.SetMaxOpenConns(1)

	// EnsureDBVersionContext initializes only the Goose ledger. The
	// platform has already applied the canonical schema.
	if err := goose.SetDialect("postgres"); err != nil {
		return errors.New("could not initialise Goose bookkeeping")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	version, err := goose.EnsureDBVersionContext(ctx, database)
	if err != nil || version != 0 {
		return errors.New("could not verify the empty Goose migration ledger")
	}
	pool, err := openPool(ctx, databaseURL, 1)
	if err != nil {
		return err
	}
	defer pool.Close()
	if err := jobs.Migrate(ctx, pool); err != nil {
		return errors.New("could not apply the River migrations")
	}
	return nil
}
