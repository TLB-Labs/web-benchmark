package reports

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/objects"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"github.com/google/uuid"
	"go.laravel.com/db"
	"go.laravel.com/queue"
)

const jobName = "reports.generate"
const CSVMediaType = "text/csv; charset=utf-8"

type Generate struct {
	OrganisationID, ReportID int64
}

func (Generate) JobName() string           { return jobName }
func (Generate) JobOptions() queue.Options { return jobs.Options() }

func (j Generate) query() *db.Query {
	return db.Table("reports").WhereEq("organisation_id", j.OrganisationID).WhereEq("id", j.ReportID)
}

func (j Generate) Handle(ctx context.Context) error {
	attempt := queue.AttemptOf(ctx)
	query := j.query()
	claimed, err := query.WhereIn("state", []string{"queued", "running"}).WhereLt("attempt_number", attempt.Number()).
		Update(ctx, db.Values{"state": "running", "attempt_number": attempt.Number(), "updated_at": time.Now().UTC()})
	if err != nil || claimed == 0 {
		return err
	}

	file, err := os.CreateTemp("", "report-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	defer file.Close()

	eligible, err := j.generateCSV(ctx, file)
	if err != nil {
		return err
	}
	if !eligible {
		failure := "requester_ineligible"
		return j.publish(ctx, attempt, "failed", nil, &failure)
	}
	size, err := file.Seek(0, io.SeekCurrent)
	if err != nil {
		return err
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return err
	}
	key := fmt.Sprintf("reports/%d/%s.csv", j.ReportID, uuid.NewString())
	if err := objects.From(ctx).Put(ctx, key, CSVMediaType, size, file); err != nil {
		return err
	}
	return j.publish(ctx, attempt, "ready", &key, nil)
}

func (j Generate) generateCSV(ctx context.Context, output io.Writer) (bool, error) {
	eligible := false
	err := directory.ReadSnapshot(ctx, func(ctx context.Context) error {
		report, err := j.query().First[models.Report](ctx)
		if err != nil {
			return err
		}
		member, err := db.Table("memberships").WhereEq("organisation_id", report.OrganisationID).
			WhereEq("id", report.RequesterMembershipID).First[models.Membership](ctx)
		if err != nil || member.State != "active" {
			return err
		}
		grants, err := directory.Grants(ctx, report.OrganisationID, member.RoleID)
		if err != nil || !slices.Contains(grants, work.SeeReports) {
			return err
		}
		eligible = true
		org, err := directory.Organisation(ctx, report.OrganisationID)
		if err != nil {
			return err
		}
		scope := work.Scope{Actor: directory.Actor{Membership: member, Grants: grants}}
		writer := bufio.NewWriter(output)
		if _, err := writer.WriteString(csvHeader); err != nil {
			return err
		}
		for row, err := range scope.ReportRows(ctx, report.ProjectID, report.TimeZone,
			report.FromDate.Format(time.DateOnly), report.ToDate.Format(time.DateOnly)) {
			if err != nil {
				return err
			}
			if err := writeRow(writer, row, org.Currency); err != nil {
				return err
			}
		}
		return writer.Flush()
	})
	return eligible, err
}

func (j Generate) publish(ctx context.Context, attempt *queue.Attempt, state string, key *string, failure *string) error {
	return db.Transaction(ctx, func(ctx context.Context) error {
		if err := jobs.LockAttempt(ctx, attempt); err != nil {
			return err
		}
		row, err := j.query().LockForUpdate().First[models.Report](ctx)
		if err != nil {
			return err
		}
		deadline, ok := ctx.Deadline()
		if !ok || row.State != "running" || row.AttemptNumber != attempt.Number() {
			return errors.New("report attempt no longer owns publication")
		}
		changed, err := j.query().WhereRaw("clock_timestamp() < ?", deadline).
			Update(ctx, terminalValues(state, key, failure))
		if err != nil {
			return err
		}
		if changed != 1 {
			return errors.New("report publication deadline expired")
		}
		return j.notifyTerminal(ctx, row, state)
	})
}

func terminalValues(state string, key *string, failure *string) db.Values {
	return db.Values{"state": state, "object_key": key, "failure_code": failure,
		"finished_at": db.Raw("statement_timestamp()"), "updated_at": db.Raw("statement_timestamp()")}
}

func (j Generate) notifyTerminal(ctx context.Context, row models.Report, state string) error {
	member, err := db.Table("memberships").WhereEq("organisation_id", j.OrganisationID).
		WhereEq("id", row.RequesterMembershipID).LockForUpdate().First[models.Membership](ctx)
	if err != nil || member.State != "active" {
		return err
	}
	finished, err := j.query().Select("finished_at").First[time.Time](ctx)
	if err != nil {
		return err
	}
	return jobs.ReportNotification(ctx, j.OrganisationID, row.RequesterMembershipID, j.ReportID, state, finished)
}

// SettleFailure runs inside the Failer transaction with the reservation
// deletion and durable failed_jobs insert.
func SettleFailure(ctx context.Context, name string, data json.RawMessage, attempts int) error {
	if name != jobName {
		return nil
	}
	var job Generate
	if err := json.Unmarshal(data, &job); err != nil || job.ReportID <= 0 || job.OrganisationID <= 0 {
		return nil
	}
	row, err := job.query().WhereIn("state", []string{"queued", "running"}).
		Where("attempt_number", "<=", min(attempts, 3)).LockForUpdate().First[models.Report](ctx)
	if db.IsNotFound(err) {
		return nil
	}
	if err != nil {
		return err
	}
	failure := "generation_failed"
	if _, err := job.query().Update(ctx, terminalValues("failed", nil, &failure)); err != nil {
		return err
	}
	return job.notifyTerminal(ctx, row, "failed")
}
