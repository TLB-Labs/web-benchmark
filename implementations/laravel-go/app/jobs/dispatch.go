// Package jobs integrates Laravel's PostgreSQL queue with committed commands.
package jobs

import (
	"context"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/objects"
	"go.laravel.com/queue"
)

const AttemptTimeout = 120 * time.Second

func Options() queue.Options {
	return queue.Options{Tries: 3, RetryFor: 0, Backoff: []time.Duration{2 * time.Second}, Timeout: AttemptTimeout}
}

// Dispatch uses Laravel's transaction-aware enqueue. It pushes the job after
// the outermost transaction commits and discards it if that transaction rolls back.
func Dispatch(ctx context.Context, job any) error {
	_, err := queue.From(ctx).Dispatch(ctx, job)
	return err
}

type DeleteFile struct {
	ObjectKey string
}

func (DeleteFile) JobOptions() queue.Options { return Options() }

func (j DeleteFile) Handle(ctx context.Context) error {
	return objects.From(ctx).Delete(ctx, j.ObjectKey)
}
