package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/bootstrap"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if concurrency, configured := os.LookupEnv("QUEUE_CONCURRENCY"); configured && len(os.Args) > 1 && os.Args[1] == "queue:work" {
		value, err := strconv.Atoi(concurrency)
		if err != nil || value < 1 {
			logger.Error("QUEUE_CONCURRENCY must be a positive integer")
			os.Exit(1)
		}
		args := []string{os.Args[0], os.Args[1], "--concurrency=" + concurrency}
		os.Args = append(args, os.Args[2:]...)
	}
	if err := bootstrap.Run(context.Background()); err != nil {
		logger.Error("Laravel Go command failed", "type", fmt.Sprintf("%T", err))
		os.Exit(1)
	}
}
