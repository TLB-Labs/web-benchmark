package jobs

import (
	"context"
	"errors"

	"github.com/riverqueue/river"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/objectstore"
)

type DeleteFile struct {
	ObjectKey string `json:"objectKey"`
}

func (DeleteFile) Kind() string { return "delete_file" }

type deletionWorker struct {
	river.WorkerDefaults[DeleteFile]
	objects *objectstore.Store
}

func (w *deletionWorker) Work(ctx context.Context, job *river.Job[DeleteFile]) error {
	if err := w.objects.Delete(ctx, job.Args.ObjectKey); err != nil {
		return errors.New("could not delete the stored file")
	}
	return nil
}
