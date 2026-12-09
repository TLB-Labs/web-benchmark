package api

import (
	"errors"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

var (
	idempotencyConflict = problemKind{409, "idempotency_key_conflict", "Idempotency key conflict", "The key has already been used with different report criteria."}
	reportNotReady      = problemKind{409, "report_not_ready", "Report not ready", "The report file is not ready."}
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
	return reportView{recordFields(r.ID, r.CreatedAt, r.UpdatedAt), publicID(r.RequesterMembershipID), r.FromDate.Time.Format(time.DateOnly),
		r.ToDate.Time.Format(time.DateOnly), nullableID(r.ProjectID), r.TimeZone, r.State, nullableInstant(r.FinishedAt), r.FailureCode}
}

func reportKey(r *http.Request) (pgtype.UUID, error) {
	const header = "Idempotency-Key"
	values := r.Header.Values(header)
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
		return pgtype.UUID{}, parameters.with(field("header", header, code))
	}
	id, err := uuid.Parse(values[0])
	return pgtype.UUID{Bytes: id, Valid: err == nil}, err
}

func (s *Server) requestReport(r *http.Request, sc scope) (response, error) {
	if err := sc.require("see_reports"); err != nil {
		return response{}, err
	}
	key, err := reportKey(r)
	if err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	from := dateValue(b.string("fromDate", true, calendarDate))
	to := dateValue(b.string("toDate", true, calendarDate))
	var projectID *int64
	if string(b.values["projectId"]) == "null" {
		b.take("projectId", false)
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
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	if projectID != nil {
		if _, err := sc.visibleProject(ctx, *projectID); err != nil {
			return response{}, err
		}
	}
	// Both requests must check the key while holding the requester lock.
	if err := sc.lockWorkMemberships(ctx, &sc.actor.ID); err != nil {
		return response{}, err
	}
	report, err := sc.queries.FindReportByKey(ctx, db.FindReportByKeyParams{
		OrganisationID: sc.organisationID, RequesterMembershipID: sc.actor.ID, IdempotencyKey: key,
	})
	if err == nil {
		if !report.FromDate.Time.Equal(from.Time) || !report.ToDate.Time.Equal(to.Time) || !sameID(report.ProjectID, projectID) {
			return response{}, idempotencyConflict.with()
		}
		return response{status: http.StatusOK, body: representReport(report), location: sc.workLocation("reports", report.ID)}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return response{}, err
	}
	org, err := sc.queries.GetOrganisation(ctx, sc.organisationID)
	if err != nil {
		return response{}, err
	}
	at := s.clock.now()
	report, err = sc.queries.CreateReport(ctx, db.CreateReportParams{
		OrganisationID: sc.organisationID, RequesterMembershipID: sc.actor.ID, IdempotencyKey: key,
		FromDate: from, ToDate: to, ProjectID: projectID, TimeZone: org.TimeZone, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	view := representReport(report)
	if err := sc.activity(at).record(ctx, "report", report.ID, "requested", nil, activityValues{
		"requesterId": view.RequesterID, "fromDate": view.FromDate, "toDate": view.ToDate, "projectId": view.ProjectID,
		"timeZone": view.TimeZone, "state": view.State,
	}); err != nil {
		return response{}, err
	}
	if err := jobs.Enqueue(ctx, s.queue, sc.tx, jobs.GenerateReport{OrganisationID: sc.organisationID, ReportID: report.ID}); err != nil {
		return response{}, err
	}
	return response{status: http.StatusAccepted, body: view, location: sc.workLocation("reports", report.ID)}, nil
}

func sameID(a, b *int64) bool {
	return a == b || a != nil && b != nil && *a == *b
}

func (s *Server) listReports(r *http.Request, sc scope) (response, error) {
	if err := sc.require("see_reports"); err != nil {
		return response{}, err
	}
	allowed := pagingFields()
	allowed["state"] = queryEnum("queued", "running", "ready", "failed")
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	ctx, p := r.Context(), pageParameters(values)
	state := optionalText(values["state"])
	rows, err := sc.queries.ListReports(ctx, db.ListReportsParams{
		OrganisationID: sc.organisationID, RequesterMembershipID: sc.actor.ID, State: state, PageOffset: p.offset, PageLimit: p.limit,
	})
	if err != nil {
		return response{}, err
	}
	count, err := sc.queries.CountReports(ctx, db.CountReportsParams{
		OrganisationID: sc.organisationID, RequesterMembershipID: sc.actor.ID, State: state,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]reportView, 0, len(rows))
	for _, report := range rows {
		items = append(items, representReport(report))
	}
	return response{status: http.StatusOK, body: page[reportView]{items, p.offset, p.limit, count}}, nil
}

func (sc scope) pathReport(r *http.Request) (db.Report, error) {
	id, err := pathID(r, "reportId")
	if err != nil {
		return db.Report{}, err
	}
	if !sc.has("see_reports") {
		return db.Report{}, notFound.with()
	}
	report, err := visible(sc.queries.GetReport(r.Context(), db.GetReportParams{
		OrganisationID: sc.organisationID, RequesterMembershipID: sc.actor.ID, ID: id,
	}))
	if err != nil {
		return report, err
	}
	_, err = query(r, nil)
	return report, err
}

func (s *Server) getReport(r *http.Request, sc scope) (response, error) {
	report, err := sc.pathReport(r)
	if err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: representReport(report)}, nil
}

func (s *Server) downloadReport(r *http.Request, sc scope) (response, error) {
	report, err := sc.pathReport(r)
	if err != nil {
		return response{}, err
	}
	if report.State != "ready" {
		return response{}, reportNotReady.with()
	}
	return response{file: &download{key: *report.ObjectKey, mediaType: jobs.ReportMediaType,
		disposition: "attachment; filename=\"report-" + publicID(report.ID) + ".csv\""}}, nil
}
