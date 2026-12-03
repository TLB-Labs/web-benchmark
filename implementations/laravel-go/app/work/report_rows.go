package work

import (
	"context"
	"iter"

	"go.laravel.com/db"
)

type ReportRow struct {
	CustomerName, ProjectName           string
	WorkOrderNumber                     int64
	WorkOrderTitle, WorkOrderClosedDate string
	TaskTitle                           string
	TaskPosition                        int32
	AssigneeName                        *string
	EstimatedMinutes, ActualMinutes     int32
	HourlyRateMinor                     int64
}

func (s Scope) ReportRows(ctx context.Context, projectID *int64, zone, from, to string) iter.Seq2[ReportRow, error] {
	orders := s.orders().WhereEq("work_orders.state", "closed")
	if projectID != nil {
		orders = orders.WhereEq("work_orders.project_id", *projectID)
	}
	rows := joinParent(joinParent(joinParent(inOrganisation("tasks", s.orgID()), "tasks", "work_orders", "work_order_id"),
		"work_orders", "projects", "project_id"), "projects", "customers", "customer_id").
		WhereEq("tasks.state", "done").
		WhereExists(orders.WhereColumn("work_orders.id", "=", "tasks.work_order_id"))
	rows = rows.LeftJoinOn("memberships", func(on *db.Query) *db.Query {
		return on.WhereColumn("memberships.organisation_id", "=", "tasks.organisation_id").
			WhereColumn("memberships.id", "=", "tasks.assignee_membership_id")
	}).LeftJoin("users", "users.id", "=", "memberships.user_id").
		Select("customers.name as customer_name", "projects.name as project_name",
			"work_orders.number as work_order_number", "work_orders.title as work_order_title",
			"tasks.title as task_title", "tasks.position as task_position", "users.name as assignee_name",
			"tasks.estimated_minutes", "tasks.actual_minutes", "tasks.hourly_rate_minor").
		SelectRaw("to_char(timezone(?, work_orders.closed_at), 'YYYY-MM-DD') AS work_order_closed_date", zone).
		WhereRaw("timezone(?, work_orders.closed_at)::date BETWEEN CAST(? AS date) AND CAST(? AS date)", zone, from, to)
	return taskOrder(rows.OrderBy("work_orders.number")).Cursor[ReportRow](ctx)
}
