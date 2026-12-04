package work

import (
	"context"

	"go.laravel.com/db"
)

type Dashboard struct {
	ActiveCustomers, ActiveProjects, OverdueOrders int
	Orders, Tasks                                  map[string]int
}

func (s Scope) dashboardQueries() (customers, projects, orders, tasks *db.Query) {
	customers = inOrganisation("customers", s.orgID()).WhereEq("customers.state", "active")
	orgProjects := inOrganisation("projects", s.orgID())
	projects = joinParent(orgProjects, "projects", "customers", "customer_id").
		WhereEq("projects.state", "active").WhereEq("customers.state", "active")
	orgTasks := inOrganisation("tasks", s.orgID())
	visibleOrders := inOrganisation("work_orders", s.orgID())
	if !s.SeesAll() {
		// Collect assignments by member so PostgreSQL can scan the assignee
		// index once per query.
		owned := visibleOrders.WhereEq("work_orders.owner_membership_id", s.Membership.ID).Select("work_orders.id")
		assigned := orgTasks.WhereEq("tasks.assignee_membership_id", s.Membership.ID).Select("tasks.work_order_id")
		visibleOrders = visibleOrders.WhereIn("work_orders.id", owned.Union(assigned))
		visibleProjectIDs := visibleOrders.Select("work_orders.project_id")
		projects = projects.WhereIn("projects.id", visibleProjectIDs)
		customers = customers.WhereIn("customers.id",
			orgProjects.WhereIn("projects.id", visibleProjectIDs).Select("projects.customer_id"))
	}
	orders = joinParent(joinParent(visibleOrders, "work_orders", "projects", "project_id"), "projects", "customers", "customer_id").
		WhereEq("projects.state", "active").WhereEq("customers.state", "active")
	tasks = orgTasks.WhereExists(orders.WhereColumn("work_orders.id", "=", "tasks.work_order_id"))
	return customers, projects, orders, tasks
}

func (s Scope) Dashboard(ctx context.Context, today string) (Dashboard, error) {
	var view Dashboard
	customers, projects, orders, tasks := s.dashboardQueries()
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
