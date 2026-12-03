package work

import (
	"context"
	"slices"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
)

type ProjectRow struct {
	models.Project
	CustomerName string
}

type OrderRow struct {
	models.WorkOrder
	ProjectName  string
	CustomerID   int64
	CustomerName string
	OwnerName    string
}

type TaskRow struct {
	models.Task
	AssigneeName *string
}

func joinParent(query *db.Query, child, parent, foreignKey string) *db.Query {
	return query.JoinOn(parent, func(on *db.Query) *db.Query {
		return on.WhereColumn(parent+".organisation_id", "=", child+".organisation_id").
			WhereColumn(parent+".id", "=", child+"."+foreignKey)
	})
}

func projectRows(query *db.Query) *db.Query {
	return joinParent(query, "projects", "customers", "customer_id").
		Select("projects.*", "customers.name as customer_name")
}

func orderRows(query *db.Query) *db.Query {
	return joinParent(query, "work_orders", "memberships", "owner_membership_id").
		Join("users", "users.id", "=", "memberships.user_id").
		Select("work_orders.*", "projects.name as project_name", "customers.id as customer_id",
			"customers.name as customer_name", "users.name as owner_name")
}

func taskRows(query *db.Query) *db.Query {
	return query.LeftJoinOn("memberships", func(on *db.Query) *db.Query {
		return on.WhereColumn("memberships.organisation_id", "=", "tasks.organisation_id").
			WhereColumn("memberships.id", "=", "tasks.assignee_membership_id")
	}).LeftJoin("users", "users.id", "=", "memberships.user_id").
		Select("tasks.*", "users.name as assignee_name")
}

func archiveFilter(query *db.Query, column, state string) *db.Query {
	if state == "all" {
		return query
	}
	if state == "" {
		state = "active"
	}
	return query.WhereEq(column, state)
}

const asciiFold = "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'"

var likeEscape = strings.NewReplacer(`\`, `\\`, "%", `\%`, "_", `\_`)

func searchPattern(search string) string {
	return "%" + likeEscape.Replace(search) + "%"
}

func (s Scope) ListCustomers(ctx context.Context, page directory.Page, search string) ([]models.Customer, int, error) {
	query := archiveFilter(s.customers(), "customers.state", page.State)
	if search != "" {
		query = query.WhereRaw(`translate(customers.name, `+asciiFold+`) COLLATE "C" LIKE ? ESCAPE E'\\'`, searchPattern(search))
	}
	return readPage[models.Customer](ctx, query, directory.Latest(query, "customers.id", "customers.created_at", page))
}

func (s Scope) ListProjects(ctx context.Context, page directory.Page, customerID int64) ([]ProjectRow, int, error) {
	query := archiveFilter(s.projects(), "projects.state", page.State)
	if customerID != 0 {
		query = query.WhereEq("projects.customer_id", customerID)
	}
	rows := directory.Latest(projectRows(query), "projects.id", "projects.created_at", page)
	return readPage[ProjectRow](ctx, query, rows)
}

type OrderFilters struct {
	ProjectID       int64
	OwnerID         int64
	AssigneeID      int64
	SearchNumber    int64
	Search          string
	State           string
	Priority        string
	Overdue         *bool
	IncludeArchived bool
}

func (s Scope) ListOrders(ctx context.Context, page directory.Page, filter OrderFilters, today string) ([]OrderRow, int, error) {
	query := joinParent(joinParent(s.orders(), "work_orders", "projects", "project_id"), "projects", "customers", "customer_id")
	if !filter.IncludeArchived {
		query = query.WhereEq("projects.state", "active").WhereEq("customers.state", "active")
	}
	if filter.ProjectID != 0 {
		query = query.WhereEq("work_orders.project_id", filter.ProjectID)
	}
	if filter.OwnerID != 0 {
		query = query.WhereEq("work_orders.owner_membership_id", filter.OwnerID)
	}
	if filter.AssigneeID != 0 {
		query = query.WhereExists(assignedTasks(filter.AssigneeID))
	}
	if filter.State != "" {
		query = query.WhereEq("work_orders.state", filter.State)
	}
	if filter.Priority != "" {
		query = query.WhereEq("work_orders.priority", filter.Priority)
	}
	if filter.Overdue != nil {
		// COALESCE treats an absent due date as false in either filter.
		query = query.WhereRaw(`COALESCE(work_orders.state IN ('draft', 'approved', 'in_progress')
			AND work_orders.due_date < CAST(? AS date), false) = ?`, today, *filter.Overdue)
	}
	if filter.Search != "" {
		query = query.WhereGroup(func(q *db.Query) *db.Query {
			q = q.WhereRaw(`translate(work_orders.title, `+asciiFold+`) COLLATE "C" LIKE ? ESCAPE E'\\'`, searchPattern(filter.Search))
			if filter.SearchNumber != 0 {
				q = q.OrWhereEq("work_orders.number", filter.SearchNumber)
			}
			return q
		})
	}
	rows := orderRows(query).OrderByDesc("work_orders.number").Offset(page.Offset).Limit(page.Limit)
	return readPage[OrderRow](ctx, query, rows)
}

func orderTasks(orgID, orderID int64) *db.Query {
	return inOrganisation("tasks", orgID).WhereEq("tasks.work_order_id", orderID)
}

func taskOrder(query *db.Query) *db.Query {
	return query.OrderBy("tasks.position").OrderByRaw(`tasks.id::text COLLATE "C"`)
}

func (s Scope) ListTasks(ctx context.Context, orderID int64, page directory.Page) ([]TaskRow, int, error) {
	query := orderTasks(s.orgID(), orderID)
	rows := taskOrder(taskRows(query)).Offset(page.Offset).Limit(page.Limit)
	return readPage[TaskRow](ctx, query, rows)
}

func readPage[T any](ctx context.Context, count, page *db.Query) ([]T, int, error) {
	total, err := count.Count(ctx)
	if err != nil {
		return nil, 0, err
	}
	rows, err := page.Get[T](ctx)
	return rows, total, err
}

func (s Scope) TaskDetail(ctx context.Context, id int64) (TaskRow, error) {
	return taskRows(s.tasks()).WhereEq("tasks.id", id).First[TaskRow](ctx)
}

func IsOverdue(order models.WorkOrder, today string) bool {
	return order.DueDate != nil && slices.Contains(openOrderStates, order.State) &&
		order.DueDate.Format(time.DateOnly) < today
}
