package httpapi

import (
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
)

type customerSummary struct {
	versionedView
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

func summariseCustomer(row models.Customer) customerSummary {
	return customerSummary{versioned(row.Versioned), row.Name, row.State}
}

func representCustomer(row models.Customer) customerView {
	return customerView{summariseCustomer(row), row.ContactName, row.Email, row.Phone, row.PostalAddress, row.Notes}
}

type projectSummary struct {
	versionedView
	Name        string    `json:"name"`
	State       string    `json:"state"`
	Customer    reference `json:"customer"`
	BudgetMinor string    `json:"budgetMinor"`
}

type projectView struct {
	projectSummary
	Description    *string          `json:"description"`
	CommittedMinor string           `json:"committedMinor"`
	ActualMinor    string           `json:"actualValueMinor"`
	RemainingMinor string           `json:"remainingMinor"`
	Progress       int64            `json:"progressPercent"`
	Counts         map[string]int64 `json:"workOrderCountsByState"`
	WorkScope      string           `json:"workScope"`
}

func summariseProject(row work.ProjectRow) projectSummary {
	return projectSummary{versioned(row.Versioned), row.Name, row.State,
		reference{wireID(row.CustomerID), row.CustomerName}, wireID(row.BudgetMinor)}
}

func representProject(row work.ProjectDetail, all bool) projectView {
	scope := "visible"
	if all {
		scope = "all"
	}
	// Committed value fits within the project's budget.
	committed, _ := strconv.ParseInt(row.Estimated, 10, 64)
	return projectView{
		projectSummary: summariseProject(row.ProjectRow), Description: row.Description,
		CommittedMinor: row.Estimated, ActualMinor: row.Actual, RemainingMinor: wireID(row.BudgetMinor - committed),
		Progress: row.Progress(), Counts: row.Counts, WorkScope: scope,
	}
}

type orderFields struct {
	versionedView
	Number   int64     `json:"number"`
	Title    string    `json:"title"`
	State    string    `json:"state"`
	Priority string    `json:"priority"`
	DueDate  *string   `json:"dueDate"`
	Overdue  bool      `json:"overdue"`
	Owner    reference `json:"owner"`
}

type orderSummary struct {
	orderFields
	Project reference `json:"project"`
}

type orderProject struct {
	reference
	Customer reference `json:"customer"`
}

type orderView struct {
	orderFields
	Project        orderProject  `json:"project"`
	Description    *string       `json:"description"`
	LastReason     *string       `json:"lastReason"`
	ClosedAt       *string       `json:"closedAt"`
	EstimatedMinor string        `json:"estimatedValueMinor"`
	ActualMinor    string        `json:"actualValueMinor"`
	Progress       int64         `json:"progressPercent"`
	TaskPreview    []taskPreview `json:"taskPreview"`
}

func representOrderFields(row work.OrderRow, today string) orderFields {
	var due *string
	if row.DueDate != nil {
		date := row.DueDate.Format(time.DateOnly)
		due = &date
	}
	return orderFields{
		versioned(row.Versioned), row.Number, row.Title, row.State, row.Priority, due, work.IsOverdue(row.WorkOrder, today),
		reference{wireID(row.OwnerMembershipID), row.OwnerName},
	}
}

func summariseOrder(row work.OrderRow, today string) orderSummary {
	return orderSummary{representOrderFields(row, today), reference{wireID(row.ProjectID), row.ProjectName}}
}

func representOrder(row work.OrderDetail, today string) orderView {
	return orderView{
		orderFields: representOrderFields(row.OrderRow, today),
		Project: orderProject{reference{wireID(row.ProjectID), row.ProjectName},
			reference{wireID(row.CustomerID), row.CustomerName}},
		Description: row.Description, LastReason: row.LastReason, ClosedAt: optionalInstant(row.ClosedAt),
		EstimatedMinor: row.Estimated, ActualMinor: row.Actual, Progress: row.Progress(),
		TaskPreview: mapRows(row.Preview, previewTask),
	}
}

type taskFields struct {
	Title    string     `json:"title"`
	State    string     `json:"state"`
	Position int32      `json:"position"`
	Assignee *reference `json:"assignee"`
}

type taskPreview struct {
	taskFields
	ID string `json:"id"`
}

type taskView struct {
	taskFields
	versionedView
	WorkOrderID      string  `json:"workOrderId"`
	Description      *string `json:"description"`
	EstimatedMinutes int32   `json:"estimatedMinutes"`
	ActualMinutes    *int32  `json:"actualMinutes"`
	HourlyRateMinor  string  `json:"hourlyRateMinor"`
	ScheduledStart   *string `json:"scheduledStart"`
	ScheduledEnd     *string `json:"scheduledEnd"`
	LastReason       *string `json:"lastReason"`
	EstimatedMinor   string  `json:"estimatedValueMinor"`
	ActualMinor      *string `json:"actualValueMinor"`
}

func representTaskFields(row work.TaskRow) taskFields {
	var assignee *reference
	if row.AssigneeMembershipID != nil && row.AssigneeName != nil {
		assignee = &reference{wireID(*row.AssigneeMembershipID), *row.AssigneeName}
	}
	return taskFields{row.Title, row.State, row.Position, assignee}
}

func previewTask(row work.TaskRow) taskPreview {
	return taskPreview{representTaskFields(row), wireID(row.ID)}
}

func representTask(row work.TaskRow) taskView {
	var actual *string
	if row.ActualMinutes != nil {
		value := wireID(work.TaskValue(*row.ActualMinutes, row.HourlyRateMinor))
		actual = &value
	}
	return taskView{
		taskFields: representTaskFields(row), versionedView: versioned(row.Versioned),
		WorkOrderID: wireID(row.WorkOrderID), Description: row.Description, EstimatedMinutes: row.EstimatedMinutes,
		ActualMinutes: row.ActualMinutes, HourlyRateMinor: wireID(row.HourlyRateMinor),
		ScheduledStart: optionalInstant(row.ScheduledStart), ScheduledEnd: optionalInstant(row.ScheduledEnd),
		LastReason: row.LastReason, EstimatedMinor: wireID(work.TaskValue(row.EstimatedMinutes, row.HourlyRateMinor)),
		ActualMinor: actual,
	}
}

func optionalInstant(value *time.Time) *string {
	if value == nil {
		return nil
	}
	text := instant(*value)
	return &text
}

func mapRows[T, R any](rows []T, view func(T) R) []R {
	items := make([]R, 0, len(rows))
	for _, row := range rows {
		items = append(items, view(row))
	}
	return items
}
