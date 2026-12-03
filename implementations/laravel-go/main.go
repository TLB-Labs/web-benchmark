package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"runtime"
	"runtime/debug"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/bootstrap"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if len(os.Args) == 1 || os.Args[1] == "serve" {
		logger.Info("Go runtime configured", "gomaxprocs", runtime.GOMAXPROCS(0), "gomemlimit", debug.SetMemoryLimit(-1))
	}
	if err := bootstrap.Run(context.Background()); err != nil {
		logger.Error("Laravel Go command failed", "type", fmt.Sprintf("%T", err))
		os.Exit(1)
	}
}
