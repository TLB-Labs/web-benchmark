package work

import (
	"context"
	"reflect"
	"slices"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

func (c Command) CreateTask(ctx context.Context, order models.WorkOrder, task *models.Task) error {
	if err := c.resolveAssignee(ctx, task.AssigneeMembershipID); err != nil {
		return err
	}
	project, err := c.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return err
	}
	if !slices.Contains(openOrderStates, order.State) {
		return directory.ErrLifecycle
	}
	if err := c.lockMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return err
	}
	if task.AssigneeMembershipID != nil {
		if err := c.requireEligibility(ctx, *task.AssigneeMembershipID, BeAssignedTasks); err != nil {
			return err
		}
	}
	if order.ApprovedAt != nil {
		if err := checkBudget(ctx, project, TaskValue(task.EstimatedMinutes, task.HourlyRateMinor)); err != nil {
			return err
		}
	}
	if err := c.checkOverlap(ctx, *task); err != nil {
		return err
	}
	task.OrganisationID, task.WorkOrderID, task.State = c.orgID(), order.ID, "to_do"
	task.Versioned = c.created()
	if err := model.Create(ctx, task); err != nil {
		return err
	}
	if err := c.taskActivity(ctx, *task, "created", nil, taskValues(*task)); err != nil {
		return err
	}
	if err := c.notifyAssignment(ctx, order, *task, nil); err != nil {
		return err
	}
	return c.advanceOrder(ctx, order)
}

func (c Command) UpdateTask(ctx context.Context, order models.WorkOrder, previous, task models.Task, version int32, editsDetails bool) error {
	reassigned := !reflect.DeepEqual(previous.AssigneeMembershipID, task.AssigneeMembershipID)
	if reassigned {
		if err := c.resolveAssignee(ctx, task.AssigneeMembershipID); err != nil {
			return err
		}
	}
	if err := checkVersion(previous.Versioned, version); err != nil {
		return err
	}
	project, err := c.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return err
	}
	if !slices.Contains(openOrderStates, order.State) || !slices.Contains(unfinishedTaskStates, previous.State) ||
		(previous.State != "to_do" && (editsDetails || task.AssigneeMembershipID == nil)) {
		return directory.ErrLifecycle
	}

	scheduleChanged := reassigned || !sameTime(previous.ScheduledStart, task.ScheduledStart) || !sameTime(previous.ScheduledEnd, task.ScheduledEnd)
	estimateChanged := previous.EstimatedMinutes != task.EstimatedMinutes || previous.HourlyRateMinor != task.HourlyRateMinor
	if scheduleChanged {
		if err := c.lockMemberships(ctx, previous.AssigneeMembershipID, task.AssigneeMembershipID); err != nil {
			return err
		}
		if reassigned && task.AssigneeMembershipID != nil {
			if err := c.requireEligibility(ctx, *task.AssigneeMembershipID, BeAssignedTasks); err != nil {
				return err
			}
		}
	}
	if order.ApprovedAt != nil && estimateChanged {
		additional := TaskValue(task.EstimatedMinutes, task.HourlyRateMinor) - TaskValue(previous.EstimatedMinutes, previous.HourlyRateMinor)
		if err := checkBudget(ctx, project, additional); err != nil {
			return err
		}
	}
	if scheduleChanged {
		if err := c.checkOverlap(ctx, task); err != nil {
			return err
		}
	}
	if !scheduleChanged && reflect.DeepEqual(taskValues(previous), taskValues(task)) {
		return nil
	}
	if err := c.saveTask(ctx, previous, task, "updated"); err != nil {
		return err
	}
	if reassigned {
		if err := c.notifyAssignment(ctx, order, task, previous.AssigneeMembershipID); err != nil {
			return err
		}
	}
	return c.advanceOrder(ctx, order)
}

func (c Command) TransitionTask(ctx context.Context, order models.WorkOrder, previous models.Task, command Transition) error {
	if err := checkVersion(previous.Versioned, command.Version); err != nil {
		return err
	}
	if _, err := c.lockActiveProject(ctx, order.ProjectID); err != nil {
		return err
	}
	if !slices.Contains(openOrderStates, order.State) || (order.State == "draft" && command.Action != "cancel") {
		return directory.ErrLifecycle
	}
	task := previous
	var allowed bool
	var action string
	switch command.Action {
	case "start":
		allowed = task.State == "to_do" && task.AssigneeMembershipID != nil
		action, task.State = "started", "in_progress"
	case "block":
		allowed = task.State == "in_progress"
		action, task.State = "blocked", "blocked"
	case "unblock":
		allowed = task.State == "blocked"
		action, task.State = "unblocked", "in_progress"
	case "finish":
		allowed = task.State == "in_progress"
		action, task.State = "finished", "done"
	case "cancel":
		allowed = slices.Contains(unfinishedTaskStates, task.State) && (order.State != "draft" || task.State == "to_do")
		action, task.State = "cancelled", "cancelled"
	}
	if !allowed {
		return directory.ErrLifecycle
	}
	if err := c.lockMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return err
	}
	if command.Reason != nil {
		task.LastReason = command.Reason
	}
	task.ActualMinutes = command.ActualMinutes
	if err := c.saveTask(ctx, previous, task, action); err != nil {
		return err
	}
	if action == "blocked" {
		r := make(recipients)
		r.add(&order.OwnerMembershipID, orderEvent("task_blocked", "task", task.ID, order, &task.Title))
		if err := c.notify(ctx, r); err != nil {
			return err
		}
	}
	if action == "started" && order.State == "approved" {
		started := order
		started.State = "in_progress"
		return c.saveOrder(ctx, order, started, "started")
	}
	return c.advanceOrder(ctx, order)
}

func (c Command) resolveAssignee(ctx context.Context, id *int64) error {
	if id == nil {
		return nil
	}
	_, err := c.membership(ctx, *id)
	return err
}

func (c Command) checkOverlap(ctx context.Context, task models.Task) error {
	if task.ScheduledStart == nil {
		return nil
	}
	overlaps, err := inOrganisation("tasks", c.orgID()).WhereEq("assignee_membership_id", *task.AssigneeMembershipID).
		WhereIn("state", unfinishedTaskStates).WhereNe("id", task.ID).
		WhereLt("scheduled_start", *task.ScheduledEnd).WhereGt("scheduled_end", *task.ScheduledStart).Exists(ctx)
	if err != nil {
		return err
	}
	if overlaps {
		return ErrOverlap
	}
	return nil
}

func sameTime(a, b *time.Time) bool {
	if a == nil || b == nil {
		return a == b
	}
	return a.Equal(*b)
}

func (c Command) saveTask(ctx context.Context, before, after models.Task, action string) error {
	err := c.advance(ctx, "tasks", before.Versioned, db.Values{
		"title": after.Title, "description": after.Description, "position": after.Position,
		"estimated_minutes": after.EstimatedMinutes, "hourly_rate_minor": after.HourlyRateMinor,
		"actual_minutes": after.ActualMinutes, "assignee_membership_id": after.AssigneeMembershipID,
		"scheduled_start": after.ScheduledStart, "scheduled_end": after.ScheduledEnd,
		"last_reason": after.LastReason, "state": after.State,
	})
	if err != nil {
		return err
	}
	return c.taskActivity(ctx, after, action, taskValues(before), taskValues(after))
}

func (c Command) taskActivity(ctx context.Context, task models.Task, action string, before, after map[string]any) error {
	parent := "work_order"
	return c.activity(ctx, directory.Activity{Type: "task", Action: action, ID: task.ID,
		ParentType: &parent, ParentID: &task.WorkOrderID, WorkOrderID: &task.WorkOrderID, Before: before, After: after})
}

func taskValues(row models.Task) map[string]any {
	return map[string]any{
		"workOrderId": strconv.FormatInt(row.WorkOrderID, 10), "title": row.Title, "description": row.Description,
		"position": row.Position, "estimatedMinutes": row.EstimatedMinutes, "hourlyRateMinor": strconv.FormatInt(row.HourlyRateMinor, 10),
		"actualMinutes": row.ActualMinutes, "assigneeId": optionalID(row.AssigneeMembershipID),
		"scheduledStart": timestamp(row.ScheduledStart), "scheduledEnd": timestamp(row.ScheduledEnd),
		"lastReason": row.LastReason, "state": row.State,
	}
}
