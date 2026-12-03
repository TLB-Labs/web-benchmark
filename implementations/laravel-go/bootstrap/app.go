package bootstrap

import (
	"archive/zip"
	"context"
	"errors"
	"io/fs"
	"log/slog"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/http"
	"go.laravel.com"
	"go.laravel.com/config"
	"go.laravel.com/db"
	"go.laravel.com/db/postgres"
	"go.laravel.com/middleware"
	"go.laravel.com/web"
)

func Run(ctx context.Context) error {
	cfg := config.Default()
	cfg.App.Name = "Web Benchmark"
	cfg.App.URL = "http://entry"
	cfg.Hashing.Rounds = 12
	cfg.Queue.Default = "database"
	cfg.Server.Host = os.Getenv("WB_LISTEN_HOST")
	if cfg.Server.Host == "" {
		cfg.Server.Host = "127.0.0.1"
	}
	if raw := os.Getenv("WB_LISTEN_PORT"); raw != "" {
		port, err := strconv.Atoi(raw)
		if err != nil || port < 1 || port > 65535 {
			return errors.New("invalid listener port")
		}
		cfg.Server.Port = port
	}
	clock, err := ParseBusinessClock(os.Getenv("WB_BUSINESS_NOW"))
	if err != nil {
		return errors.New("invalid business observation instant")
	}
	poolSize := 0 // Laravel's default is ten open and idle connections.
	if raw := os.Getenv("DB_MAX_CONNECTIONS"); raw != "" {
		var err error
		poolSize, err = strconv.Atoi(raw)
		if err != nil || poolSize < 2 {
			return errors.New("invalid database pool size")
		}
	}
	cfg.Database.URL = os.Getenv("WB_DATABASE_URL")
	if cfg.Database.URL == "" {
		return errors.New("database binding is required")
	}
	conn, err := db.Open(db.Config{
		URL: cfg.Database.URL, MaxConnections: poolSize, Init: []string{"SET TIME ZONE 'UTC'"},
	}, postgres.Driver)
	if err != nil {
		return err
	}
	defer conn.Close()

	zones, err := loadTimeZones()
	if err != nil {
		return err
	}
	handlers := httpapi.Handlers{TimeZones: zones, BusinessNow: clock.Now}
	app, err := laravel.New(laravel.Options{
		Config: cfg, DB: conn, Drivers: []db.Driver{postgres.Driver}, Logger: logger(),
		Routes: laravel.Routes{Bare: handlers.Routes},
		Errors: web.Errors{Render: httpapi.RenderProblem, Report: reportDatabaseError},
		Middleware: func(m *laravel.Middleware, _ *config.Config) {
			m.Proxies = []string{"127.0.0.1"}
			m.Remove(middleware.SpoofMethods{}, middleware.TrimStrings{}, middleware.ConvertEmptyStrings{})
		},
	})
	if err != nil {
		return err
	}
	defer app.Close()
	return app.Run(ctx)
}

func loadTimeZones() (map[string]*time.Location, error) {
	raw, err := os.ReadFile("/app/time-zones.txt")
	if err != nil {
		return nil, err
	}
	data, err := zip.OpenReader("/app/tzdata.whl")
	if err != nil {
		return nil, err
	}
	defer data.Close()
	zones := make(map[string]*time.Location)
	for name := range strings.FieldsSeq(string(raw)) {
		bytes, err := fs.ReadFile(data, "tzdata/zoneinfo/"+name)
		if err != nil {
			return nil, err
		}
		zones[name], err = time.LoadLocationFromTZData(name, bytes)
		if err != nil {
			return nil, err
		}
	}
	return zones, nil
}

// Do not log framework failure messages, SQL, stacks, URLs or request input.
type safeHandler struct{ slog.Handler }

func (h safeHandler) Handle(ctx context.Context, record slog.Record) error {
	if record.Level >= slog.LevelWarn {
		record.Message = "Laravel operation failed"
	}
	return h.Handler.Handle(ctx, record)
}

func (h safeHandler) WithAttrs(attrs []slog.Attr) slog.Handler {
	return safeHandler{h.Handler.WithAttrs(attrs)}
}

func (h safeHandler) WithGroup(name string) slog.Handler {
	return safeHandler{h.Handler.WithGroup(name)}
}

func logger() *slog.Logger {
	return slog.New(safeHandler{slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{
		Level: slog.LevelInfo,
		ReplaceAttr: func(_ []string, attr slog.Attr) slog.Attr {
			switch attr.Key {
			case slog.TimeKey, slog.LevelKey, slog.MessageKey, "request_id", "type", "command",
				"method", "status", "duration_ms", "gomaxprocs", "gomemlimit", "sqlstate":
				return attr
			default:
				return slog.Attr{}
			}
		},
	})})
}

func reportDatabaseError(ctx context.Context, err error) {
	if query, ok := errors.AsType[*db.QueryError](err); ok && query.Code != "" {
		slog.ErrorContext(ctx, "Database operation failed", "sqlstate", query.Code)
	}
}
