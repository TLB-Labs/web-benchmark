package work

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
)

// Integer division rounds each task before summation. SUM(bigint) in
// PostgreSQL returns numeric, which preserves totals above the bigint range.
const (
	estimatedValue = "(tasks.estimated_minutes::bigint * tasks.hourly_rate_minor + 30) / 60"
	actualValue    = "(tasks.actual_minutes::bigint * tasks.hourly_rate_minor + 30) / 60"
)

func TaskValue(minutes int32, rate int64) int64 {
	return (int64(minutes)*rate + 30) / 60
}

type Totals struct {
	Estimated string
	Actual    string
	Eligible  int64
	Done      int64
}

func (t Totals) Progress() int64 {
	if t.Eligible == 0 {
		return 0
	}
	return 100 * t.Done / t.Eligible
}

func taskTotals(ctx context.Context, query *db.Query, estimatedFilter string) (Totals, error) {
	return query.SelectRaw("COALESCE(SUM(" + estimatedValue + ") FILTER (WHERE " + estimatedFilter + "), 0)::text AS estimated").
		SelectRaw("COALESCE(SUM(" + actualValue + ") FILTER (WHERE tasks.state = 'done'), 0)::text AS actual").
		SelectRaw("COUNT(*) FILTER (WHERE " + estimatedFilter + ") AS eligible").
		SelectRaw("COUNT(*) FILTER (WHERE " + estimatedFilter + " AND tasks.state = 'done') AS done").
		First[Totals](ctx)
}

func projectOrders(orgID, projectID int64) *db.Query {
	return inOrganisation("work_orders", orgID).WhereEq("work_orders.project_id", projectID)
}

func projectTasks(orgID int64, orders *db.Query) *db.Query {
	return inOrganisation("tasks", orgID).
		JoinSub(orders.Select("work_orders.id", "work_orders.approved_at"), "project_orders", "project_orders.id", "=", "tasks.work_order_id")
}

type ProjectDetail struct {
	ProjectRow
	Totals
	Counts map[string]int64
}

func (s Scope) ProjectDetail(ctx context.Context, id int64) (ProjectDetail, error) {
	row, err := projectRows(s.projects()).WhereEq("projects.id", id).First[ProjectRow](ctx)
	detail := ProjectDetail{ProjectRow: row}
	if err != nil {
		return detail, err
	}

	orders := s.visibleOrders(projectOrders(s.orgID(), id))
	counts, err := orders.Select("work_orders.state").SelectRaw("COUNT(*) AS count").
		GroupBy("work_orders.state").Get[struct {
		State string
		Count int64
	}](ctx)
	if err != nil {
		return detail, err
	}
	detail.Counts = make(map[string]int64, len(OrderStates))
	for _, state := range OrderStates {
		detail.Counts[state] = 0
	}
	for _, count := range counts {
		detail.Counts[count.State] = count.Count
	}
	detail.Totals, err = taskTotals(ctx, projectTasks(s.orgID(), orders), "project_orders.approved_at IS NOT NULL AND tasks.state <> 'cancelled'")
	return detail, err
}

type OrderDetail struct {
	OrderRow
	Totals
	Preview []TaskRow
}

func (s Scope) OrderDetail(ctx context.Context, id int64) (OrderDetail, error) {
	query := joinParent(joinParent(s.orders(), "work_orders", "projects", "project_id"), "projects", "customers", "customer_id")
	row, err := orderRows(query).WhereEq("work_orders.id", id).First[OrderRow](ctx)
	detail := OrderDetail{OrderRow: row}
	if err != nil {
		return detail, err
	}
	tasks := orderTasks(s.orgID(), id)
	detail.Totals, err = taskTotals(ctx, tasks, "tasks.state <> 'cancelled'")
	if err != nil {
		return detail, err
	}
	detail.Preview, err = taskOrder(taskRows(tasks)).Limit(10).Get[TaskRow](ctx)
	return detail, err
}

func checkBudget(ctx context.Context, project models.Project, additional int64) error {
	orders := projectOrders(project.OrganisationID, project.ID).WhereNotNull("work_orders.approved_at")
	exceeded, err := projectTasks(project.OrganisationID, orders).WhereNe("tasks.state", "cancelled").
		SelectRaw("COALESCE(SUM("+estimatedValue+"), 0) + CAST(? AS bigint) > CAST(? AS bigint)", additional, project.BudgetMinor).
		First[bool](ctx)
	if err != nil {
		return err
	}
	if exceeded {
		return ErrBudget
	}
	return nil
}

func estimatedForGuard(ctx context.Context, tasks *db.Query) (int64, error) {
	// Values above every legal project budget are equivalent for a guard.
	return tasks.WhereNe("tasks.state", "cancelled").
		SelectRaw("LEAST(COALESCE(SUM(" + estimatedValue + "), 0), 1000000000001)::bigint AS estimate").
		First[int64](ctx)
}
