package api

import (
	"errors"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

var (
	idempotencyConflict = problemType{409, "idempotency_key_conflict", "Idempotency key conflict", "The key has already been used with different report criteria."}
	reportNotReady      = problemType{409, "report_not_ready", "Report not ready", "The report file is not ready."}
	uuidV4              = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
)

type reportView struct {
	record
	RequesterID string  `json:"requesterId"`
	FromDate    string  `json:"fromDate"`
	ToDate      string  `json:"toDate"`
	ProjectID   *string `json:"projectId"`
	TimeZone    string  `json:"timeZone"`
	State       string  `json:"state"`
	FinishedAt  *string `json:"finishedAt"`
	FailureCode *string `json:"failureCode"`
}

func representReport(r db.Report) reportView {
	return reportView{recordFields(r.ID, r.CreatedAt, r.UpdatedAt), decimalID(r.RequesterMembershipID), r.FromDate.Time.Format(time.DateOnly),
		r.ToDate.Time.Format(time.DateOnly), nullableID(r.ProjectID), r.TimeZone, r.State, nullableInstant(r.FinishedAt), r.FailureCode}
}

func reportKey(c *gin.Context) (pgtype.UUID, error) {
	const header = "Idempotency-Key"
	values := c.Request.Header.Values(header)
	code := ""
	switch {
	case len(values) == 0:
		code = "required"
	case len(values) > 1 || strings.Contains(values[0], ","):
		code = "duplicate"
	case !uuidV4.MatchString(values[0]):
		code = "invalid_format"
	}
	if code != "" {
		return pgtype.UUID{}, parameters.error(issue("header", header, code))
	}
	id, err := uuid.Parse(values[0])
	return pgtype.UUID{Bytes: id, Valid: err == nil}, err
}

func (s *server) requestReport(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("see_reports"); err != nil {
		return result{}, err
	}
	key, err := reportKey(c)
	if err != nil {
		return result{}, err
	}
	var from, to pgtype.Date
	var projectID *int64
	if err := bindWorkJSON(c, func(b *object) {
		from, to = b.requiredDate("fromDate"), b.requiredDate("toDate")
		if string(b.fields["projectId"]) == "null" {
			b.field("projectId", false)
		} else {
			projectID = b.id("projectId", false)
		}
		if from.Valid && to.Valid {
			switch {
			case to.Time.Before(from.Time):
				b.reject("toDate", "invalid_combination")
			case to.Time.After(from.Time.AddDate(0, 0, 365)):
				b.reject("toDate", "out_of_range")
			}
		}
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	if projectID != nil {
		if _, err := org.visibleProject(ctx, *projectID); err != nil {
			return result{}, err
		}
	}
	// Both requests must check the key while holding the requester lock.
	if err := org.lockWorkMemberships(ctx, &org.actor.ID); err != nil {
		return result{}, err
	}
	report, err := org.queries.FindReportByKey(ctx, db.FindReportByKeyParams{
		OrganisationID: org.id, RequesterMembershipID: org.actor.ID, IdempotencyKey: key,
	})
	if err == nil {
		if !report.FromDate.Time.Equal(from.Time) || !report.ToDate.Time.Equal(to.Time) || !sameID(report.ProjectID, projectID) {
			return result{}, idempotencyConflict.error()
		}
		return result{status: http.StatusOK, value: representReport(report), location: org.workLocation("reports", report.ID)}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return result{}, err
	}
	settings, err := org.queries.OrganisationByID(ctx, org.id)
	if err != nil {
		return result{}, err
	}
	at := commandTime()
	report, err = org.queries.CreateReport(ctx, db.CreateReportParams{
		OrganisationID: org.id, RequesterMembershipID: org.actor.ID, IdempotencyKey: key,
		FromDate: from, ToDate: to, ProjectID: projectID, TimeZone: settings.TimeZone, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	view := representReport(report)
	if err := org.activity(at).record(ctx, "report", report.ID, "requested", nil, values{
		"requesterId": view.RequesterID, "fromDate": view.FromDate, "toDate": view.ToDate, "projectId": view.ProjectID,
		"timeZone": view.TimeZone, "state": view.State,
	}); err != nil {
		return result{}, err
	}
	if err := jobs.Enqueue(ctx, s.queue, org.tx, jobs.GenerateReport{OrganisationID: org.id, ReportID: report.ID}); err != nil {
		return result{}, err
	}
	return result{status: http.StatusAccepted, value: view, location: org.workLocation("reports", report.ID)}, nil
}

func sameID(a, b *int64) bool {
	return a == b || a != nil && b != nil && *a == *b
}

func (s *server) listReports(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("see_reports"); err != nil {
		return result{}, err
	}
	allowed := paginationRules()
	allowed["state"] = queryEnum("queued", "running", "ready", "failed")
	queryValues, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	ctx, p := c.Request.Context(), readPagination(queryValues)
	state := optionalText(queryValues.Get("state"))
	rows, err := org.queries.ListReports(ctx, db.ListReportsParams{
		OrganisationID: org.id, RequesterMembershipID: org.actor.ID, State: state, PageOffset: p.Offset, PageLimit: p.Limit,
	})
	if err != nil {
		return result{}, err
	}
	count, err := org.queries.CountReports(ctx, db.CountReportsParams{
		OrganisationID: org.id, RequesterMembershipID: org.actor.ID, State: state,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]reportView, 0, len(rows))
	for _, report := range rows {
		items = append(items, representReport(report))
	}
	return result{status: http.StatusOK, value: page[reportView]{p, items, count}}, nil
}

func (org *organisationScope) pathReport(c *gin.Context) (db.Report, error) {
	id, err := pathID(c, "reportId")
	if err != nil {
		return db.Report{}, err
	}
	if !org.has("see_reports") {
		return db.Report{}, notFound.error()
	}
	report, err := visible(org.queries.GetReport(c.Request.Context(), db.GetReportParams{
		OrganisationID: org.id, RequesterMembershipID: org.actor.ID, ID: id,
	}))
	if err != nil {
		return report, err
	}
	_, err = validateQuery(c, nil)
	return report, err
}

func (s *server) getReport(c *gin.Context, org *organisationScope) (result, error) {
	report, err := org.pathReport(c)
	if err != nil {
		return result{}, err
	}
	return result{status: http.StatusOK, value: representReport(report)}, nil
}

func (s *server) downloadReport(c *gin.Context, org *organisationScope) (result, error) {
	report, err := org.pathReport(c)
	if err != nil {
		return result{}, err
	}
	if report.State != "ready" {
		return result{}, reportNotReady.error()
	}
	return result{file: &download{key: *report.ObjectKey, mediaType: jobs.ReportMediaType,
		disposition: "attachment; filename=\"report-" + decimalID(report.ID) + ".csv\""}}, nil
}

func (b *object) requiredDate(key string) pgtype.Date {
	var date pgtype.Date
	b.text(key, true, func(value string) (string, string) {
		parsed, err := time.Parse(time.DateOnly, value)
		if err != nil || !datePattern.MatchString(value) || parsed.Year() < 1 {
			return value, "invalid_format"
		}
		date = pgtype.Date{Time: parsed, Valid: true}
		return value, ""
	})
	return date
}
