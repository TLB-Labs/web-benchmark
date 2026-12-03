package api

import (
	"context"
	"strconv"

	"github.com/jackc/pgx/v5/pgtype"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func minor(value int64) string { return strconv.FormatInt(value, 10) }

func nullableID(id *int64) *string {
	if id == nil {
		return nil
	}
	return new(publicID(*id))
}

func nullableInstant(t pgtype.Timestamptz) *string {
	if !t.Valid {
		return nil
	}
	return new(instant(t.Time))
}

func nullableDate(date pgtype.Date) *string {
	if !date.Valid {
		return nil
	}
	return new(date.Time.Format("2006-01-02"))
}

func progress(done, eligible int64) int64 {
	if eligible == 0 {
		return 0
	}
	return 100 * done / eligible
}

type customerSummary struct {
	versioned
	Name  string `json:"name"`
	State string `json:"state"`
}

type customerView struct {
	customerSummary
	ContactName   *string `json:"contactName"`
	Email         *string `json:"email"`
	Phone         *string `json:"phone"`
	PostalAddress *string `json:"postalAddress"`
	Notes         *string `json:"notes"`
}

func summarizeCustomer(c db.Customer) customerSummary {
	return customerSummary{versioned{recordFields(c.ID, c.CreatedAt, c.UpdatedAt), c.Version}, c.Name, c.State}
}

func representCustomer(c db.Customer) customerView {
	return customerView{summarizeCustomer(c), c.ContactName, c.Email, c.Phone, c.PostalAddress, c.Notes}
}

func customerValues(c db.Customer) activityValues {
	return activityValues{"name": c.Name, "contactName": c.ContactName, "email": c.Email, "phone": c.Phone,
		"postalAddress": c.PostalAddress, "notes": c.Notes, "state": c.State}
}

type projectSummary struct {
	versioned
	Name     string    `json:"name"`
	State    string    `json:"state"`
	Customer reference `json:"customer"`
	Budget   string    `json:"budgetMinor"`
}

type projectView struct {
	projectSummary
	Description *string          `json:"description"`
	Committed   string           `json:"committedMinor"`
	Actual      string           `json:"actualValueMinor"`
	Remaining   string           `json:"remainingMinor"`
	Progress    int64            `json:"progressPercent"`
	Counts      map[string]int64 `json:"workOrderCountsByState"`
	WorkScope   string           `json:"workScope"`
}

func summarizeProject(p db.Project, customerName string) projectSummary {
	return projectSummary{
		versioned{recordFields(p.ID, p.CreatedAt, p.UpdatedAt), p.Version},
		p.Name, p.State, reference{publicID(p.CustomerID), customerName}, minor(p.BudgetMinor),
	}
}

func (s scope) projectResponse(ctx context.Context, row db.GetVisibleProjectRow, status int, location string) (response, error) {
	p := row.Project
	rollup, err := s.queries.GetProjectRollup(ctx, db.GetProjectRollupParams{
		OrganisationID: s.organisationID, ProjectID: p.ID, ActorID: s.actor.ID, AllWork: s.seesAllWork(), BudgetMinor: p.BudgetMinor,
	})
	if err != nil {
		return response{}, err
	}
	workScope := "visible"
	if s.seesAllWork() {
		workScope = "all"
	}
	view := projectView{
		projectSummary: summarizeProject(p, row.CustomerName), Description: p.Description,
		Committed: rollup.Committed, Actual: rollup.Actual, Remaining: rollup.Remaining,
		Progress: progress(rollup.Done, rollup.Eligible), WorkScope: workScope,
		Counts: map[string]int64{
			"draft": rollup.Draft, "approved": rollup.Approved, "in_progress": rollup.InProgress,
			"completed": rollup.Completed, "closed": rollup.Closed, "cancelled": rollup.Cancelled,
		},
	}
	return response{status: status, location: location, body: view}, nil
}

func projectValues(p db.Project) activityValues {
	return activityValues{"name": p.Name, "description": p.Description, "customerId": publicID(p.CustomerID),
		"budgetMinor": minor(p.BudgetMinor), "state": p.State}
}

type workOrderFields struct {
	versioned
	Number   int64     `json:"number"`
	Title    string    `json:"title"`
	State    string    `json:"state"`
	Priority string    `json:"priority"`
	DueDate  *string   `json:"dueDate"`
	Overdue  bool      `json:"overdue"`
	Owner    reference `json:"owner"`
}

type workOrderSummary struct {
	workOrderFields
	Project reference `json:"project"`
}

type workOrderProject struct {
	reference
	Customer reference `json:"customer"`
}

type workOrderView struct {
	workOrderFields
	Project     workOrderProject `json:"project"`
	Description *string          `json:"description"`
	LastReason  *string          `json:"lastReason"`
	ClosedAt    *string          `json:"closedAt"`
	Estimated   string           `json:"estimatedValueMinor"`
	Actual      string           `json:"actualValueMinor"`
	Progress    int64            `json:"progressPercent"`
	TaskPreview []taskPreview    `json:"taskPreview"`
}

func representOrderFields(w db.WorkOrder, ownerName string, today pgtype.Date) workOrderFields {
	return workOrderFields{
		versioned: versioned{recordFields(w.ID, w.CreatedAt, w.UpdatedAt), w.Version},
		Number:    w.Number, Title: w.Title, State: w.State, Priority: w.Priority,
		DueDate: nullableDate(w.DueDate), Owner: reference{publicID(w.OwnerMembershipID), ownerName},
		Overdue: openWorkOrder(w.State) && w.DueDate.Valid && w.DueDate.Time.Before(today.Time),
	}
}

func workOrderValues(w db.WorkOrder) activityValues {
	return activityValues{"number": w.Number, "projectId": publicID(w.ProjectID), "title": w.Title,
		"description": w.Description, "priority": w.Priority, "dueDate": nullableDate(w.DueDate),
		"ownerId": publicID(w.OwnerMembershipID), "state": w.State, "lastReason": w.LastReason, "closedAt": nullableInstant(w.ClosedAt)}
}

type taskFields struct {
	Title    string     `json:"title"`
	Position int32      `json:"position"`
	State    string     `json:"state"`
	Assignee *reference `json:"assignee"`
}

type taskPreview struct {
	ID string `json:"id"`
	taskFields
}

type taskView struct {
	versioned
	taskFields
	WorkOrderID      string  `json:"workOrderId"`
	Description      *string `json:"description"`
	EstimatedMinutes int32   `json:"estimatedMinutes"`
	HourlyRate       string  `json:"hourlyRateMinor"`
	ActualMinutes    *int32  `json:"actualMinutes"`
	ScheduledStart   *string `json:"scheduledStart"`
	ScheduledEnd     *string `json:"scheduledEnd"`
	LastReason       *string `json:"lastReason"`
	Estimated        string  `json:"estimatedValueMinor"`
	Actual           *string `json:"actualValueMinor"`
}

func value(minutes int32, rate int64) int64 { return (int64(minutes)*rate + 30) / 60 }

func representTaskFields(t db.Task, assigneeName *string) taskFields {
	var assignee *reference
	if t.AssigneeMembershipID != nil && assigneeName != nil {
		assignee = &reference{publicID(*t.AssigneeMembershipID), *assigneeName}
	}
	return taskFields{t.Title, t.Position, t.State, assignee}
}

func representTask(t db.Task, assigneeName *string) taskView {
	var actual *string
	if t.ActualMinutes != nil {
		actual = new(minor(value(*t.ActualMinutes, t.HourlyRateMinor)))
	}
	return taskView{
		versioned:  versioned{recordFields(t.ID, t.CreatedAt, t.UpdatedAt), t.Version},
		taskFields: representTaskFields(t, assigneeName), WorkOrderID: publicID(t.WorkOrderID),
		Description: t.Description, EstimatedMinutes: t.EstimatedMinutes, HourlyRate: minor(t.HourlyRateMinor),
		ActualMinutes: t.ActualMinutes, ScheduledStart: nullableInstant(t.ScheduledStart),
		ScheduledEnd: nullableInstant(t.ScheduledEnd), LastReason: t.LastReason,
		Estimated: minor(value(t.EstimatedMinutes, t.HourlyRateMinor)), Actual: actual,
	}
}

func taskValues(t db.Task) activityValues {
	return activityValues{"workOrderId": publicID(t.WorkOrderID), "title": t.Title, "description": t.Description,
		"position": t.Position, "estimatedMinutes": t.EstimatedMinutes, "hourlyRateMinor": minor(t.HourlyRateMinor),
		"actualMinutes": t.ActualMinutes, "assigneeId": nullableID(t.AssigneeMembershipID), "scheduledStart": nullableInstant(t.ScheduledStart),
		"scheduledEnd": nullableInstant(t.ScheduledEnd), "lastReason": t.LastReason, "state": t.State}
}
