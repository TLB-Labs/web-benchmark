package work

import (
	"context"

	"go.laravel.com/db"
)

type Dashboard struct {
	ActiveCustomers, ActiveProjects, OverdueOrders int
	Orders, Tasks                                  map[string]int
}

func (s Scope) Dashboard(ctx context.Context, today string) (Dashboard, error) {
	var view Dashboard
	customers := s.customers().WhereEq("customers.state", "active")
	projects := joinParent(s.projects(), "projects", "customers", "customer_id").
		WhereEq("projects.state", "active").WhereEq("customers.state", "active")
	orders := joinParent(joinParent(s.orders(), "work_orders", "projects", "project_id"), "projects", "customers", "customer_id").
		WhereEq("projects.state", "active").WhereEq("customers.state", "active")
	tasks := inOrganisation("tasks", s.orgID()).WhereExists(orders.WhereColumn("work_orders.id", "=", "tasks.work_order_id"))

	var err error
	view.ActiveCustomers, err = customers.Count(ctx)
	if err != nil {
		return view, err
	}
	view.ActiveProjects, err = projects.Count(ctx)
	if err != nil {
		return view, err
	}
	view.Orders, err = stateCounts(ctx, orders, "work_orders.state", OrderStates)
	if err != nil {
		return view, err
	}
	view.Tasks, err = stateCounts(ctx, tasks, "tasks.state", []string{"to_do", "in_progress", "blocked", "done", "cancelled"})
	if err != nil {
		return view, err
	}
	view.OverdueOrders, err = orders.WhereIn("work_orders.state", openOrderStates).
		WhereRaw("work_orders.due_date < CAST(? AS date)", today).Count(ctx)
	return view, err
}

func stateCounts(ctx context.Context, query *db.Query, column string, states []string) (map[string]int, error) {
	rows, err := query.Select(column).SelectRaw("count(*) AS count").GroupBy(column).Get[struct {
		State string
		Count int
	}](ctx)
	if err != nil {
		return nil, err
	}
	counts := make(map[string]int, len(states))
	for _, state := range states {
		counts[state] = 0
	}
	for _, row := range rows {
		counts[row.State] = row.Count
	}
	return counts, nil
}
