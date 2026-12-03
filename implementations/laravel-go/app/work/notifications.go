package work

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
)

type recipients map[int64][]jobs.Event

func (r recipients) add(memberID *int64, event jobs.Event) {
	if memberID != nil {
		r[*memberID] = append(r[*memberID], event)
	}
}

func orderEvent(event, recordType string, id int64, order models.WorkOrder, taskTitle *string) jobs.Event {
	return jobs.Event{Type: event, RecordType: recordType, RecordID: id,
		WorkOrderNumber: &order.Number, WorkOrderTitle: &order.Title, TaskTitle: taskTitle}
}

func (c Command) notify(ctx context.Context, recipients recipients) error {
	return jobs.Notify(ctx, c.orgID(), c.Membership.ID, c.now, recipients)
}

func (c Command) notifyAssignment(ctx context.Context, order models.WorkOrder, task models.Task, previous *int64) error {
	r := make(recipients)
	r.add(previous, orderEvent("task_unassigned", "task", task.ID, order, &task.Title))
	r.add(task.AssigneeMembershipID, orderEvent("task_assigned", "task", task.ID, order, &task.Title))
	return c.notify(ctx, r)
}

func (c Command) notifyOrder(ctx context.Context, order models.WorkOrder, action string, changed []models.Task) error {
	r := make(recipients)
	orderNotice := func(name string) jobs.Event { return orderEvent(name, "work_order", order.ID, order, nil) }

	switch action {
	case "approved", "signed_off", "owner_changed":
		r.add(&order.OwnerMembershipID, orderNotice("work_order_"+action))
	case "refused_sign_off":
		r.add(&order.OwnerMembershipID, orderNotice("work_order_sign_off_refused"))
		for _, task := range changed {
			r.add(task.AssigneeMembershipID, orderEvent("task_reopened", "task", task.ID, order, &task.Title))
		}
	case "cancelled":
		event := orderNotice("work_order_cancelled")
		r.add(&order.OwnerMembershipID, event)
		for _, task := range changed {
			r.add(task.AssigneeMembershipID, event)
		}
	case "completed":
		signers := inOrganisation("role_permissions", c.orgID()).
			WhereColumn("role_permissions.role_id", "=", "memberships.role_id").
			Join("permissions", "permissions.id", "=", "role_permissions.permission_id").
			WhereIn("permissions.name", []string{SeeAllWork, SignOffWorkOrders}).
			Select("role_permissions.role_id").GroupBy("role_permissions.role_id").HavingRaw("count(*) = 2")
		ids, err := inOrganisation("memberships", c.orgID()).WhereEq("state", "active").
			WhereExists(signers).Pluck[int64](ctx, "id")
		if err != nil {
			return err
		}
		event := orderNotice("work_order_completed")
		for _, id := range ids {
			r.add(&id, event)
		}
	}
	return c.notify(ctx, r)
}

func (c Command) notifyComment(ctx context.Context, id int64, parent ContributionParent) error {
	order := parent.Order
	r := make(recipients)
	var title *string
	if parent.Type == "task" {
		title = &parent.Task.Title
	}
	event := orderEvent("comment_added", "comment", id, order, title)
	r.add(&order.OwnerMembershipID, event)
	if parent.Type == "task" {
		r.add(parent.Task.AssigneeMembershipID, event)
	} else {
		ids, err := orderTasks(c.orgID(), order.ID).WhereIn("tasks.state", unfinishedTaskStates).
			WhereNotNull("tasks.assignee_membership_id").Pluck[int64](ctx, "tasks.assignee_membership_id")
		if err != nil {
			return err
		}
		for _, id := range ids {
			r.add(&id, event)
		}
	}
	return c.notify(ctx, r)
}
