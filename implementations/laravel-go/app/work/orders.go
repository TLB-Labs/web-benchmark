package work

import (
	"context"
	"reflect"
	"slices"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

func (c Command) CreateOrder(ctx context.Context, row *models.WorkOrder) error {
	if _, err := c.Project(ctx, row.ProjectID); err != nil {
		return err
	}
	if _, err := c.membership(ctx, row.OwnerMembershipID); err != nil {
		return err
	}
	if _, err := c.lockActiveProject(ctx, row.ProjectID); err != nil {
		return err
	}
	if err := c.lockMemberships(ctx, &row.OwnerMembershipID); err != nil {
		return err
	}
	if err := c.requireEligibility(ctx, row.OwnerMembershipID, OwnWorkOrders); err != nil {
		return err
	}

	// PostgreSQL returns the increment from this UPDATE. If creation or
	// activity insertion fails, the transaction also rolls back the counter.
	number, err := inOrganisation("work_order_counters", c.orgID()).Select("last_number").
		UpdateReturning[int64](ctx, db.Values{"last_number": db.Raw("last_number + 1"), "updated_at": c.now})
	if err != nil {
		return err
	}
	row.Number = number
	row.OrganisationID, row.State, row.Versioned = c.orgID(), "draft", c.created()
	if err := model.Create(ctx, row); err != nil {
		return err
	}
	return c.orderActivity(ctx, *row, "created", nil, orderValues(*row))
}

func (c Command) UpdateOrder(ctx context.Context, previous, proposed models.WorkOrder, version int32) error {
	ownerChanged := previous.OwnerMembershipID != proposed.OwnerMembershipID
	if ownerChanged {
		if _, err := c.membership(ctx, proposed.OwnerMembershipID); err != nil {
			return err
		}
	}
	if err := checkVersion(previous.Versioned, version); err != nil {
		return err
	}
	if _, err := c.lockActiveProject(ctx, previous.ProjectID); err != nil {
		return err
	}
	if !slices.Contains(openOrderStates, previous.State) {
		return directory.ErrLifecycle
	}
	if ownerChanged {
		if err := c.lockMemberships(ctx, &previous.OwnerMembershipID, &proposed.OwnerMembershipID); err != nil {
			return err
		}
		if err := c.requireEligibility(ctx, proposed.OwnerMembershipID, OwnWorkOrders); err != nil {
			return err
		}
		if err := c.notifyOrder(ctx, proposed, "owner_changed", nil); err != nil {
			return err
		}
	}
	return c.saveOrder(ctx, previous, proposed, "updated")
}

type Transition struct {
	Version       int32
	Action        string
	Reason        *string
	TaskIDs       []int64
	ActualMinutes *int32
}

func (c Command) TransitionOrder(ctx context.Context, previous models.WorkOrder, command Transition) error {
	var selected []models.Task
	if command.Action == "refuse_sign_off" {
		var err error
		selected, err = c.tasks().WhereRaw("tasks.id = ANY(CAST(? AS bigint[]))", command.TaskIDs).Get[models.Task](ctx)
		if err != nil {
			return err
		}
		if len(selected) != len(command.TaskIDs) {
			return &db.NotFoundError{}
		}
	}
	if err := checkVersion(previous.Versioned, command.Version); err != nil {
		return err
	}
	project, err := c.lockActiveProject(ctx, previous.ProjectID)
	if err != nil {
		return err
	}
	order := previous
	tasks := orderTasks(c.orgID(), order.ID)
	var action string
	var changed []models.Task

	switch command.Action {
	case "approve":
		if order.State != "draft" {
			return directory.ErrLifecycle
		}
		value, err := estimatedForGuard(ctx, tasks)
		if err != nil {
			return err
		}
		if value == 0 {
			return directory.ErrLifecycle
		}
		if err := checkBudget(ctx, project, value); err != nil {
			return err
		}
		action, order.State = "approved", "approved"
		if order.ApprovedAt == nil {
			order.ApprovedAt = &c.now
		}
	case "complete":
		if order.State != "in_progress" {
			return directory.ErrLifecycle
		}
		unfinished, err := tasks.WhereIn("tasks.state", unfinishedTaskStates).Exists(ctx)
		if err != nil {
			return err
		}
		done, err := tasks.WhereEq("tasks.state", "done").Exists(ctx)
		if err != nil {
			return err
		}
		if unfinished || !done {
			return directory.ErrLifecycle
		}
		action, order.State = "completed", "completed"
	case "sign_off":
		if order.State != "completed" {
			return directory.ErrLifecycle
		}
		action, order.State, order.ClosedAt = "signed_off", "closed", &c.now
	case "refuse_sign_off":
		if order.State != "completed" {
			return directory.ErrLifecycle
		}
		for _, task := range selected {
			if task.WorkOrderID != order.ID || task.State != "done" {
				return directory.ErrLifecycle
			}
		}
		if err := c.cascadeTasks(ctx, selected, "reopened", "in_progress", command.Reason); err != nil {
			return err
		}
		changed = selected
		action, order.State, order.LastReason = "refused_sign_off", "in_progress", command.Reason
	case "cancel":
		if !slices.Contains(openOrderStates, order.State) {
			return directory.ErrLifecycle
		}
		unfinished, err := tasks.WhereIn("tasks.state", unfinishedTaskStates).Get[models.Task](ctx)
		if err != nil {
			return err
		}
		if err := c.cascadeTasks(ctx, unfinished, "cancelled", "cancelled", command.Reason); err != nil {
			return err
		}
		changed = unfinished
		action, order.State, order.LastReason = "cancelled", "cancelled", command.Reason
	default:
		return directory.ErrLifecycle
	}

	if err := c.notifyOrder(ctx, order, action, changed); err != nil {
		return err
	}
	return c.saveOrder(ctx, previous, order, action)
}

func (c Command) cascadeTasks(ctx context.Context, tasks []models.Task, action, state string, reason *string) error {
	assignees := make([]*int64, 0, len(tasks))
	for _, task := range tasks {
		assignees = append(assignees, task.AssigneeMembershipID)
	}
	if err := c.lockMemberships(ctx, assignees...); err != nil {
		return err
	}
	for _, previous := range tasks {
		task := previous
		task.State, task.LastReason = state, reason
		if action == "reopened" {
			task.ScheduledStart, task.ScheduledEnd, task.ActualMinutes = nil, nil, nil
		}
		if err := c.saveTask(ctx, previous, task, action); err != nil {
			return err
		}
	}
	return nil
}

func (c Command) advanceOrder(ctx context.Context, order models.WorkOrder) error {
	return c.advance(ctx, "work_orders", order.Versioned, db.Values{})
}

func (c Command) saveOrder(ctx context.Context, previous, proposed models.WorkOrder, action string) error {
	before, after := orderValues(previous), orderValues(proposed)
	if reflect.DeepEqual(before, after) {
		return nil
	}
	err := c.advance(ctx, "work_orders", previous.Versioned, db.Values{
		"title": proposed.Title, "description": proposed.Description, "priority": proposed.Priority,
		"due_date": proposed.DueDate, "owner_membership_id": proposed.OwnerMembershipID, "state": proposed.State,
		"last_reason": proposed.LastReason, "approved_at": proposed.ApprovedAt, "closed_at": proposed.ClosedAt,
	})
	if err != nil {
		return err
	}
	return c.orderActivity(ctx, proposed, action, before, after)
}

func (c Command) orderActivity(ctx context.Context, order models.WorkOrder, action string, before, after map[string]any) error {
	parent := "project"
	return c.activity(ctx, directory.Activity{Type: "work_order", Action: action, ID: order.ID,
		ParentType: &parent, ParentID: &order.ProjectID, WorkOrderID: &order.ID, Before: before, After: after})
}

func orderValues(row models.WorkOrder) map[string]any {
	return map[string]any{
		"number": row.Number, "projectId": strconv.FormatInt(row.ProjectID, 10),
		"title": row.Title, "description": row.Description, "priority": row.Priority, "dueDate": date(row.DueDate),
		"ownerId": strconv.FormatInt(row.OwnerMembershipID, 10), "state": row.State, "lastReason": row.LastReason,
		"closedAt": timestamp(row.ClosedAt),
	}
}
