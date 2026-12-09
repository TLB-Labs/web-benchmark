// Package reports requests and generates requester-scoped closed work reports.
package reports

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

var ErrConflict = errors.New("report idempotency key conflict")
var States = []string{"queued", "running", "ready", "failed"}

func recipient(s work.Scope) *db.Query {
	return db.Table("reports").WhereEq("organisation_id", s.Membership.OrganisationID).
		WhereEq("requester_membership_id", s.Membership.ID)
}

func Find(ctx context.Context, s work.Scope, id int64) (models.Report, error) {
	return recipient(s).WhereEq("id", id).First[models.Report](ctx)
}

func List(ctx context.Context, s work.Scope, page directory.Page) ([]models.Report, int, error) {
	query := recipient(s)
	if page.State != "" {
		query = query.WhereEq("state", page.State)
	}
	total, err := query.Count(ctx)
	if err != nil {
		return nil, 0, err
	}
	rows, err := directory.Latest(query, "reports.id", "reports.created_at", page).Get[models.Report](ctx)
	return rows, total, err
}

func Request(ctx context.Context, s work.Scope, row models.Report) (models.Report, bool, error) {
	if row.ProjectID != nil {
		if _, err := s.Project(ctx, *row.ProjectID); err != nil {
			return row, false, err
		}
	}
	// Both requests must check the key while holding the requester lock.
	if _, err := db.SelectOne[int64](ctx, `
		SELECT id FROM memberships WHERE organisation_id = ? AND id = ? FOR NO KEY UPDATE`,
		s.Membership.OrganisationID, s.Membership.ID); err != nil {
		return row, false, err
	}
	existing, err := recipient(s).WhereEq("idempotency_key", row.IdempotencyKey).First[models.Report](ctx)
	if err == nil {
		if !row.FromDate.Equal(existing.FromDate) || !row.ToDate.Equal(existing.ToDate) || !sameProject(row.ProjectID, existing.ProjectID) {
			return row, false, ErrConflict
		}
		return existing, false, nil
	}
	if !db.IsNotFound(err) {
		return row, false, err
	}
	org, err := directory.Organisation(ctx, s.Membership.OrganisationID)
	if err != nil {
		return row, false, err
	}
	now := time.Now().UTC().Truncate(time.Microsecond)
	row.OrganisationID, row.RequesterMembershipID, row.TimeZone, row.State = org.ID, s.Membership.ID, org.TimeZone, "queued"
	row.CreatedAt, row.UpdatedAt = now, now
	if err := model.Create(ctx, &row); err != nil {
		return row, false, err
	}
	var projectID *string
	if row.ProjectID != nil {
		id := strconv.FormatInt(*row.ProjectID, 10)
		projectID = &id
	}
	values := map[string]any{
		"requesterId": strconv.FormatInt(s.Membership.ID, 10), "fromDate": row.FromDate.Format(time.DateOnly),
		"toDate": row.ToDate.Format(time.DateOnly), "projectId": projectID, "timeZone": row.TimeZone, "state": row.State,
	}
	if err := directory.WriteActivity(ctx, s.Membership.ID, org.ID, now,
		directory.Activity{Type: "report", Action: "requested", ID: row.ID, After: values}); err != nil {
		return row, false, err
	}
	err = jobs.Dispatch(ctx, Generate{OrganisationID: org.ID, ReportID: row.ID})
	return row, true, err
}

func sameProject(a, b *int64) bool {
	if a == nil || b == nil {
		return a == b
	}
	return *a == *b
}
