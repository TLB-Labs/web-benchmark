package httpapi

import (
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/reports"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/web"
)

var idempotencyFormat = regexp.MustCompile("^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
var reportNotReady = problemKind{409, "report_not_ready", "Report not ready", "The report has not published a file."}

type reportView struct {
	recordView
	RequesterID string  `json:"requesterId"`
	ProjectID   *string `json:"projectId"`
	FromDate    string  `json:"fromDate"`
	ToDate      string  `json:"toDate"`
	TimeZone    string  `json:"timeZone"`
	State       string  `json:"state"`
	FinishedAt  *string `json:"finishedAt"`
	FailureCode *string `json:"failureCode"`
}

func representReport(row models.Report) reportView {
	var project *string
	if row.ProjectID != nil {
		id := wireID(*row.ProjectID)
		project = &id
	}
	return reportView{record(row.Record), wireID(row.RequesterMembershipID), project,
		row.FromDate.Format(time.DateOnly), row.ToDate.Format(time.DateOnly), row.TimeZone,
		row.State, nullableInstant(row.FinishedAt), row.FailureCode}
}

func listReports(r *web.Request) *web.Response {
	page, _, err := pageParameters(r, map[string]queryRule{"state": queryChoice(reports.States...)})
	if err != nil {
		return fail(err)
	}
	rows, total, err := reports.List(r, workScope(r), page)
	if err != nil {
		return fail(err)
	}
	return web.JSON(pageView[reportView]{mapRows(rows, representReport), page.Offset, page.Limit, total})
}

func reportKey(r *web.Request, next web.Next) *web.Response {
	values := r.Header.Values("Idempotency-Key")
	code := ""
	switch {
	case len(values) == 0:
		code = "required"
	case len(values) > 1 || strings.Contains(values[0], ","):
		code = "duplicate"
	case !idempotencyFormat.MatchString(values[0]):
		code = "invalid_format"
	}
	if code != "" {
		return fail(parameters.with(field("header", "Idempotency-Key", code)))
	}
	return next(r)
}

func createReport(r *web.Request) *web.Response {
	b := jsonBody(r)
	for _, field := range []string{"fromDate", "toDate"} {
		if _, present := b.members[field]; !present {
			b.add(field, "required")
		}
	}
	from, to := b.calendarDate("fromDate"), b.calendarDate("toDate")
	var projectID *int64
	if raw, present := b.members["projectId"]; present && raw.Kind() == 'n' {
		delete(b.members, "projectId")
	} else {
		projectID = b.id("projectId", false)
	}
	if from != nil && to != nil {
		switch {
		case to.Before(*from):
			b.add("toDate", "invalid_combination")
		case to.After(from.AddDate(0, 0, 365)):
			b.add("toDate", "out_of_range")
		}
	}
	if err := b.finish(); err != nil {
		return fail(err)
	}
	row, created, err := reports.Request(r, workScope(r), models.Report{
		ProjectID: projectID, IdempotencyKey: r.Header.Get("Idempotency-Key"), FromDate: *from, ToDate: *to,
	})
	if err != nil {
		return fail(err)
	}
	status := http.StatusOK
	if created {
		status = http.StatusAccepted
	}
	location := "/organisations/" + wireID(row.OrganisationID) + "/reports/" + wireID(row.ID)
	return web.JSON(representReport(row)).WithStatus(status).WithHeader("Location", location)
}

func reportTarget(r *web.Request) (models.Report, error) {
	id, err := pathID(r, "reportId")
	if err != nil {
		return models.Report{}, err
	}
	s := workScope(r)
	if !slices.Contains(s.Grants, work.SeeReports) {
		return models.Report{}, notFound.with()
	}
	row, err := reports.Find(r, s, id)
	if err != nil {
		return row, err
	}
	_, err = queryFields(r, nil)
	return row, err
}

func getReport(r *web.Request) *web.Response {
	row, err := reportTarget(r)
	if err != nil {
		return fail(err)
	}
	return web.JSON(representReport(row))
}

func (h Handlers) downloadReport(r *web.Request) *web.Response {
	row, err := reportTarget(r)
	if err != nil {
		return fail(err)
	}
	if row.State != "ready" {
		return fail(reportNotReady.with())
	}
	return streamObject(r, h.Objects, *row.ObjectKey, reports.CSVMediaType, `attachment; filename="report-`+wireID(row.ID)+`.csv"`, -1)
}
