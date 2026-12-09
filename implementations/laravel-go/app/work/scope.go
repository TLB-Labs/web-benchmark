// Package work manages the customer, project, work order and task hierarchy.
package work

import (
	"context"
	"slices"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/auth"
	"go.laravel.com/db"
)

const (
	ManageCustomers   = "manage_customers"
	ManageProjects    = "manage_projects"
	SeeAllWork        = "see_all_work"
	ManageWorkOrders  = "manage_work_orders"
	ApproveWorkOrders = "approve_work_orders"
	SignOffWorkOrders = "sign_off_work_orders"
	OwnWorkOrders     = "own_work_orders"
	BeAssignedTasks   = "be_assigned_tasks"
)

var (
	OrderStates          = []string{"draft", "approved", "in_progress", "completed", "closed", "cancelled"}
	Priorities           = []string{"low", "normal", "high", "urgent"}
	OrderActions         = []string{"approve", "complete", "sign_off", "refuse_sign_off", "cancel"}
	TaskActions          = []string{"start", "block", "unblock", "finish", "cancel"}
	openOrderStates      = []string{"draft", "approved", "in_progress"}
	unfinishedTaskStates = []string{"to_do", "in_progress", "blocked"}
)

type Scope struct{ directory.Actor }

func (s Scope) orgID() int64 { return s.Membership.OrganisationID }

func (s Scope) SeesAll() bool { return slices.Contains(s.Grants, SeeAllWork) }

func (s Scope) MayManage(order models.WorkOrder) auth.Ability[models.User] {
	if order.OwnerMembershipID == s.Membership.ID {
		return s.MayUse()
	}
	return s.MayUse(ManageWorkOrders)
}

func (s Scope) MayTransitionOrder(order models.WorkOrder, action string) auth.Ability[models.User] {
	switch action {
	case "approve":
		return s.MayUse(ApproveWorkOrders)
	case "sign_off", "refuse_sign_off":
		return s.MayUse(SignOffWorkOrders)
	case "complete":
		return s.MayManage(order)
	default: // cancel
		return s.MayUse(ManageWorkOrders)
	}
}

func (s Scope) MayTransitionTask(order models.WorkOrder, task models.Task, action string) auth.Ability[models.User] {
	if action != "cancel" && task.AssigneeMembershipID != nil && *task.AssigneeMembershipID == s.Membership.ID {
		return s.MayUse()
	}
	return s.MayManage(order)
}

func inOrganisation(table string, orgID int64) *db.Query {
	return db.Table(table).WhereEq(table+".organisation_id", orgID)
}

func relatedRows(table, parent, foreignKey string) *db.Query {
	return db.Table(table).WhereColumn(table+".organisation_id", "=", parent+".organisation_id").
		WhereColumn(table+"."+foreignKey, "=", parent+".id")
}

func (s Scope) visibleOrders(query *db.Query) *db.Query {
	if s.SeesAll() {
		return query
	}
	// Collect assignments by member so PostgreSQL scans the assignee index
	// once per lookup.
	owned := inOrganisation("work_orders", s.orgID()).
		WhereEq("work_orders.owner_membership_id", s.Membership.ID).Select("work_orders.id")
	assigned := inOrganisation("tasks", s.orgID()).
		WhereEq("tasks.assignee_membership_id", s.Membership.ID).Select("tasks.work_order_id")
	return query.WhereIn("work_orders.id", owned.Union(assigned))
}

func assignedTasks(memberID int64) *db.Query {
	return relatedRows("tasks", "work_orders", "work_order_id").WhereEq("tasks.assignee_membership_id", memberID)
}

func (s Scope) customers() *db.Query {
	query := inOrganisation("customers", s.orgID())
	if !s.SeesAll() {
		projects := relatedRows("projects", "customers", "customer_id").WhereExists(
			s.visibleOrders(relatedRows("work_orders", "projects", "project_id")))
		query = query.WhereExists(projects)
	}
	return query
}

func (s Scope) projects() *db.Query {
	query := inOrganisation("projects", s.orgID())
	if !s.SeesAll() {
		query = query.WhereExists(s.visibleOrders(relatedRows("work_orders", "projects", "project_id")))
	}
	return query
}

func (s Scope) orders() *db.Query {
	return s.visibleOrders(inOrganisation("work_orders", s.orgID()))
}

func (s Scope) tasks() *db.Query {
	query := inOrganisation("tasks", s.orgID())
	if !s.SeesAll() {
		query = query.WhereExists(s.orders().WhereColumn("work_orders.id", "=", "tasks.work_order_id"))
	}
	return query
}

func (s Scope) Customer(ctx context.Context, id int64, lock bool) (models.Customer, error) {
	if lock {
		if _, err := db.SelectOne[int64](ctx, `
			SELECT id FROM customers WHERE organisation_id = ? AND id = ? FOR NO KEY UPDATE`, s.orgID(), id); err != nil {
			return models.Customer{}, err
		}
	}
	return s.customers().WhereEq("customers.id", id).First[models.Customer](ctx)
}

func (s Scope) LockProjectEdit(ctx context.Context, id int64) error {
	// Project creation and restoration must exclude a customer archive.
	if _, err := db.SelectOne[int64](ctx, `
		SELECT c.id FROM projects p JOIN customers c
		ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
		WHERE p.organisation_id = ? AND p.id = ? FOR SHARE OF c`, s.orgID(), id); err != nil {
		return err
	}
	_, err := s.lockProject(ctx, id)
	return err
}

// The order lock protects task positions, the order version and cascades.
func (s Scope) LockOrder(ctx context.Context, id int64) error {
	_, err := db.SelectOne[int64](ctx, `
		SELECT id FROM work_orders WHERE organisation_id = ? AND id = ? FOR NO KEY UPDATE`, s.orgID(), id)
	return err
}

func (s Scope) LockTaskOrder(ctx context.Context, id int64) error {
	_, err := db.SelectOne[int64](ctx, `
		SELECT w.id FROM tasks t JOIN work_orders w
		ON w.organisation_id = t.organisation_id AND w.id = t.work_order_id
		WHERE t.organisation_id = ? AND t.id = ? FOR NO KEY UPDATE OF w`, s.orgID(), id)
	return err
}

func (s Scope) Project(ctx context.Context, id int64) (models.Project, error) {
	return s.projects().WhereEq("projects.id", id).First[models.Project](ctx)
}

func (s Scope) Order(ctx context.Context, id int64) (models.WorkOrder, error) {
	return s.orders().WhereEq("work_orders.id", id).First[models.WorkOrder](ctx)
}

func (s Scope) Task(ctx context.Context, id int64) (models.Task, error) {
	return s.tasks().WhereEq("tasks.id", id).First[models.Task](ctx)
}
