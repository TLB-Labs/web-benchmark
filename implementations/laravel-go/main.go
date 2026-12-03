package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/bootstrap"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if err := bootstrap.Run(context.Background()); err != nil {
		logger.Error("Laravel Go command failed", "type", fmt.Sprintf("%T", err))
		os.Exit(1)
	}
}
