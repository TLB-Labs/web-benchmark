package jobs

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"slices"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/riverqueue/river"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/objectstore"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

const ReportMediaType = "text/csv; charset=utf-8"

type GenerateReport struct {
	OrganisationID int64 `json:"organisationId"`
	ReportID       int64 `json:"reportId"`
}

func (GenerateReport) Kind() string { return "generate_report" }

type reportWorker struct {
	river.WorkerDefaults[GenerateReport]
	pool    *pgxpool.Pool
	objects *objectstore.Store
}

func (*reportWorker) Timeout(*river.Job[GenerateReport]) time.Duration { return attemptLimit }

func (w *reportWorker) Work(ctx context.Context, job *river.Job[GenerateReport]) error {
	if err := w.generate(ctx, job); err != nil {
		// River retains attempt errors in the queue. Exclude dependency messages.
		return errors.New("could not generate the report")
	}
	return nil
}

func (w *reportWorker) generate(ctx context.Context, job *river.Job[GenerateReport]) error {
	attempt := int32(job.Attempt)
	report, err := db.New(w.pool).StartReport(ctx, db.StartReportParams{
		OrganisationID: job.Args.OrganisationID, ID: job.Args.ReportID, AttemptNumber: attempt,
	})
	if errors.Is(err, pgx.ErrNoRows) {
		// Only a newer reservation or a terminal report can win this guard.
		return nil
	}
	if err != nil {
		return err
	}

	spool, err := os.CreateTemp("", "wb-report-*")
	if err != nil {
		return err
	}
	defer os.Remove(spool.Name())
	defer spool.Close()

	var eligible bool
	err = pgx.BeginTxFunc(ctx, w.pool, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		if err := boundTransaction(ctx, tx); err != nil {
			return err
		}
		q := db.New(tx)
		requester, err := q.GetMembership(ctx, db.GetMembershipParams{OrganisationID: report.OrganisationID, ID: report.RequesterMembershipID})
		if err != nil {
			return err
		}
		eligible = requester.Membership.State == "active" && slices.Contains(requester.Permissions, "see_reports")
		if !eligible {
			return nil
		}
		org, err := q.GetOrganisation(ctx, report.OrganisationID)
		if err != nil {
			return err
		}
		return writeReportCSV(ctx, q, spool, report, org.Currency, slices.Contains(requester.Permissions, "see_all_work"))
	})
	if err != nil {
		return err
	}

	var key, failure *string
	if eligible {
		id, err := uuid.NewRandom()
		if err != nil {
			return err
		}
		objectKey := fmt.Sprintf("reports/%d/%d/%s.csv", report.OrganisationID, report.ID, id)
		info, err := spool.Stat()
		if err != nil {
			return err
		}
		if _, err := spool.Seek(0, io.SeekStart); err != nil {
			return err
		}
		if err := w.objects.Put(ctx, objectKey, ReportMediaType, spool, info.Size()); err != nil {
			return err
		}
		key = &objectKey
	} else {
		code := "requester_ineligible"
		failure = &code
	}
	return pgx.BeginFunc(ctx, w.pool, func(tx pgx.Tx) error {
		if err := boundTransaction(ctx, tx); err != nil {
			return err
		}
		if err := finishReport(ctx, db.New(tx), job.Args, &attempt, key, failure); err != nil {
			return err
		}
		return complete(ctx, tx, job)
	})
}

func finishReport(ctx context.Context, q *db.Queries, args GenerateReport, attempt *int32, key, failure *string) error {
	at := time.Now().UTC().Truncate(time.Microsecond)
	state, event := "ready", "report_ready"
	if failure != nil {
		state, event = "failed", "report_failed"
	}
	report, err := q.FinishReport(ctx, db.FinishReportParams{
		OrganisationID: args.OrganisationID, ID: args.ReportID, AttemptNumber: attempt,
		State: state, ObjectKey: key, FailureCode: failure, FinishedAt: at,
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	status, err := q.LockReportRequester(ctx, db.LockReportRequesterParams{OrganisationID: report.OrganisationID, ID: report.RequesterMembershipID})
	if err != nil || status != "active" {
		return err
	}
	command, err := uuid.NewRandom()
	if err != nil {
		return err
	}
	return writeNotification(ctx, q, db.CreateNotificationParams{
		OrganisationID: report.OrganisationID, RecipientMembershipID: report.RequesterMembershipID, ActorType: "worker",
		ReportID: &report.ID, CommandID: pgtype.UUID{Bytes: command, Valid: true}, EventAt: at,
	}, []Event{{Type: event, RecordType: "report", RecordID: report.ID}})
}

// The River rescuer can discard a lost third reservation without running a
// worker callback. Reconcile from its durable records so restarts do not
// leave unfinished reports behind.
func reconcileReports(ctx context.Context, pool *pgxpool.Pool, log *slog.Logger) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for ctx.Err() == nil {
		run, cancel := context.WithTimeout(ctx, 2*time.Second)
		err := reconcileReportBatch(run, pool)
		cancel()
		if err != nil && ctx.Err() == nil {
			log.Error("could not reconcile discarded reports")
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func reconcileReportBatch(ctx context.Context, pool *pgxpool.Pool) error {
	const query = `
		SELECT r.organisation_id, r.id
		FROM wb_queue.river_job j
		JOIN public.reports r ON r.organisation_id = (j.args->>'organisationId')::bigint
			AND r.id = (j.args->>'reportId')::bigint
		WHERE j.queue = $1 AND j.kind = $2 AND j.state = 'discarded' AND r.state IN ('queued', 'running')
		ORDER BY j.id LIMIT 100
	`
	rows, err := pool.Query(ctx, query, queueName, (GenerateReport{}).Kind())
	if err != nil {
		return err
	}
	reports, err := pgx.CollectRows(rows, pgx.RowToStructByPos[GenerateReport])
	if err != nil {
		return err
	}
	failure := "generation_failed"
	for _, report := range reports {
		if err := pgx.BeginFunc(ctx, pool, func(tx pgx.Tx) error {
			if err := boundTransaction(ctx, tx); err != nil {
				return err
			}
			return finishReport(ctx, db.New(tx), report, nil, nil, &failure)
		}); err != nil {
			return err
		}
	}
	return nil
}
