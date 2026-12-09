package api

import (
	"context"
	"net/http"
	"reflect"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (org *organisationScope) pathTask(c *gin.Context) (db.GetWorkTaskRow, db.WorkOrder, error) {
	id, err := pathID(c, "taskId")
	if err != nil {
		return db.GetWorkTaskRow{}, db.WorkOrder{}, err
	}
	ctx := c.Request.Context()
	if org.workWrite {
		if err := org.lockTaskOrder(ctx, id); err != nil {
			return db.GetWorkTaskRow{}, db.WorkOrder{}, err
		}
	}
	task, err := visible(org.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: org.id, ID: id}))
	if err != nil {
		return task, db.WorkOrder{}, err
	}
	order, err := org.visibleWorkOrder(ctx, task.Task.WorkOrderID)
	return task, order.WorkOrder, err
}

func (s *server) listTasks(c *gin.Context, org *organisationScope) (result, error) {
	row, err := org.pathWorkOrder(c)
	if err != nil {
		return result{}, err
	}
	paging, _, err := pageQuery(c, false)
	if err != nil {
		return result{}, err
	}
	ctx, id := c.Request.Context(), row.WorkOrder.ID
	total, err := org.queries.CountWorkTasks(ctx, db.CountWorkTasksParams{OrganisationID: org.id, WorkOrderID: id})
	if err != nil {
		return result{}, err
	}
	rows, err := org.queries.ListWorkTasks(ctx, db.ListWorkTasksParams{
		OrganisationID: org.id, WorkOrderID: id, PageLimit: paging.Limit, PageOffset: paging.Offset,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]taskView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representTask(row.Task, row.AssigneeName))
	}
	return ok(page[taskView]{pagination: paging, Items: items, Total: total}), nil
}

func (s *server) getTask(c *gin.Context, org *organisationScope) (result, error) {
	task, _, err := org.pathTask(c)
	if err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	return ok(representTask(task.Task, task.AssigneeName)), nil
}

type taskEdit struct {
	assignee, details bool
}

func applyTaskFields(b *object, task *db.Task, create bool) taskEdit {
	assignee := b.has("assigneeId")
	if assignee {
		task.AssigneeMembershipID = nil
		text := b.nullableString("assigneeId", func(text string) (string, string) {
			return text, queryID(text)
		}, nil)
		if text != nil {
			task.AssigneeMembershipID = optionalID(*text)
		}
	}
	start, end := b.has("scheduledStart"), b.has("scheduledEnd")
	if start {
		task.ScheduledStart = b.scheduleTime("scheduledStart", task.ScheduledStart)
	}
	if end {
		task.ScheduledEnd = b.scheduleTime("scheduledEnd", task.ScheduledEnd)
	}
	details := len(b.fields) > 0
	assign(&task.Title, b.text("title", create, workName))
	task.Description = b.nullableString("description", multiline(4000), task.Description)
	assign(&task.Position, b.integer("position", create, 1, 1_000_000))
	assign(&task.EstimatedMinutes, b.integer("estimatedMinutes", create, 0, maxMinutes))
	assign(&task.HourlyRateMinor, b.amount("hourlyRateMinor", create, maxRate))
	b.requireChange(create || assignee || start || end || details)
	b.requireCombination(start == end && task.ScheduledStart.Valid == task.ScheduledEnd.Valid &&
		(!task.ScheduledStart.Valid || (task.AssigneeMembershipID != nil && task.ScheduledStart.Time.Before(task.ScheduledEnd.Time))))
	return taskEdit{assignee: assignee, details: details}
}

func (s *server) createTask(c *gin.Context, org *organisationScope) (result, error) {
	row, err := org.pathWorkOrder(c)
	if err != nil {
		return result{}, err
	}
	order := row.WorkOrder
	if !org.canManageOrder(order) {
		return result{}, forbidden.error()
	}
	var input db.Task
	if err := bindWorkJSON(c, func(body *object) {
		applyTaskFields(body, &input, true)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	var assignee db.MembershipByIDRow
	if input.AssigneeMembershipID != nil {
		assignee, err = org.workMembership(ctx, *input.AssigneeMembershipID)
		if err != nil {
			return result{}, err
		}
	}
	project, err := org.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return result{}, err
	}
	if !openWorkOrder(order.State) {
		return result{}, lifecycle.error()
	}
	if input.AssigneeMembershipID != nil {
		if err := org.lockWorkMemberships(ctx, input.AssigneeMembershipID); err != nil {
			return result{}, err
		}
		if err := checkEligibility(assignee, "be_assigned_tasks"); err != nil {
			return result{}, err
		}
	}
	if order.ApprovedAt.Valid {
		if err := org.checkBudget(ctx, order.ProjectID, project.BudgetMinor, value(input.EstimatedMinutes, input.HourlyRateMinor), nil); err != nil {
			return result{}, err
		}
	}
	if err := org.checkSchedule(ctx, input); err != nil {
		return result{}, err
	}
	at := commandTime()
	task, err := org.queries.CreateTask(ctx, db.CreateTaskParams{
		OrganisationID: org.id, WorkOrderID: order.ID, AssigneeMembershipID: input.AssigneeMembershipID,
		Title: input.Title, Description: input.Description, Position: input.Position, EstimatedMinutes: input.EstimatedMinutes,
		HourlyRateMinor: input.HourlyRateMinor, ScheduledStart: input.ScheduledStart, ScheduledEnd: input.ScheduledEnd, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := recordTask(ctx, org.activity(at), task, "created", nil, taskValues(task)); err != nil {
		return result{}, err
	}
	if err := org.advanceWorkOrder(ctx, order.ID, org.activity(at)); err != nil {
		return result{}, err
	}
	batch := make(notificationBatch)
	batch.add("task_assigned", "task", task.ID, order, &task, task.AssigneeMembershipID)
	if err := s.enqueueNotifications(ctx, org, at, batch); err != nil {
		return result{}, err
	}
	return createdIn(org.id, "tasks", task.ID, representTask(task, assignee.UserName)), nil
}

func (s *server) updateTask(c *gin.Context, org *organisationScope) (result, error) {
	row, order, err := org.pathTask(c)
	if err != nil {
		return result{}, err
	}
	if !org.canManageOrder(order) {
		return result{}, forbidden.error()
	}
	task, next := row.Task, row.Task
	var version int32
	var edit taskEdit
	if err := bindWorkJSON(c, func(body *object) {
		version = body.version()
		edit = applyTaskFields(body, &next, false)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	var assignee db.MembershipByIDRow
	if edit.assignee && next.AssigneeMembershipID != nil {
		assignee, err = org.workMembership(ctx, *next.AssigneeMembershipID)
		if err != nil {
			return result{}, err
		}
	}
	if version != task.Version {
		return result{}, stale.error()
	}
	project, err := org.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return result{}, err
	}
	if !openWorkOrder(order.State) || (task.State != "to_do" &&
		((task.State != "in_progress" && task.State != "blocked") || edit.details || next.AssigneeMembershipID == nil)) {
		return result{}, lifecycle.error()
	}
	assigneeChanged := !reflect.DeepEqual(task.AssigneeMembershipID, next.AssigneeMembershipID)
	scheduleChanged := assigneeChanged || task.ScheduledStart != next.ScheduledStart || task.ScheduledEnd != next.ScheduledEnd
	if scheduleChanged {
		if err := org.lockWorkMemberships(ctx, task.AssigneeMembershipID, next.AssigneeMembershipID); err != nil {
			return result{}, err
		}
		if assigneeChanged && next.AssigneeMembershipID != nil {
			if err := checkEligibility(assignee, "be_assigned_tasks"); err != nil {
				return result{}, err
			}
		}
	}
	if order.ApprovedAt.Valid && (task.EstimatedMinutes != next.EstimatedMinutes || task.HourlyRateMinor != next.HourlyRateMinor) {
		delta := value(next.EstimatedMinutes, next.HourlyRateMinor) - value(task.EstimatedMinutes, task.HourlyRateMinor)
		if err := org.checkBudget(ctx, order.ProjectID, project.BudgetMinor, delta, nil); err != nil {
			return result{}, err
		}
	}
	if scheduleChanged {
		if err := org.checkSchedule(ctx, next); err != nil {
			return result{}, err
		}
	}
	if reflect.DeepEqual(task, next) {
		return ok(representTask(task, row.AssigneeName)), nil
	}
	activity := org.activity(commandTime())
	if err := saveTask(ctx, activity, task, next, "updated"); err != nil {
		return result{}, err
	}
	if err := org.advanceWorkOrder(ctx, order.ID, activity); err != nil {
		return result{}, err
	}
	if assigneeChanged {
		batch := make(notificationBatch)
		batch.add("task_unassigned", "task", next.ID, order, &next, task.AssigneeMembershipID)
		batch.add("task_assigned", "task", next.ID, order, &next, next.AssigneeMembershipID)
		if err := s.enqueueNotifications(ctx, org, activity.at, batch); err != nil {
			return result{}, err
		}
	}
	return org.updatedTaskResponse(ctx, order.ID, task.ID)
}

func (s *server) transitionTask(c *gin.Context, org *organisationScope) (result, error) {
	row, order, err := org.pathTask(c)
	if err != nil {
		return result{}, err
	}
	task := row.Task
	var reason *string
	var actual *int32
	action, version, err := bindTransition(c, taskActions, func(action string) error {
		if org.canManageOrder(order) || (action != "cancel" && task.AssigneeMembershipID != nil && *task.AssigneeMembershipID == org.actor.ID) {
			return nil
		}
		return forbidden.error()
	}, func(body *object, action string) {
		switch action {
		case "block", "cancel":
			reason = body.text("reason", true, multiline(500))
		case "finish":
			actual = body.integer("actualMinutes", true, 0, maxMinutes)
		}
	})
	if err != nil {
		return result{}, err
	}
	if version != task.Version {
		return result{}, stale.error()
	}
	ctx := c.Request.Context()
	if _, err := org.lockActiveProject(ctx, order.ProjectID); err != nil {
		return result{}, err
	}
	if !openWorkOrder(order.State) || (order.State == "draft" && (action != "cancel" || task.State != "to_do")) {
		return result{}, lifecycle.error()
	}
	var allowed bool
	var newState, activityAction string
	switch action {
	case "start":
		allowed, newState, activityAction = task.State == "to_do" && task.AssigneeMembershipID != nil, "in_progress", "started"
	case "block":
		allowed, newState, activityAction = task.State == "in_progress", "blocked", "blocked"
	case "unblock":
		allowed, newState, activityAction = task.State == "blocked", "in_progress", "unblocked"
	case "finish":
		allowed, newState, activityAction = task.State == "in_progress", "done", "finished"
	case "cancel":
		allowed, newState, activityAction = task.State == "to_do" || task.State == "in_progress" || task.State == "blocked", "cancelled", "cancelled"
	}
	if !allowed {
		return result{}, lifecycle.error()
	}
	if err := org.lockWorkMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return result{}, err
	}
	activity := org.activity(commandTime())
	next := task
	next.State, next.ActualMinutes = newState, actual
	if reason != nil {
		next.LastReason = reason
	}
	if err := saveTask(ctx, activity, task, next, activityAction); err != nil {
		return result{}, err
	}
	if action == "start" && order.State == "approved" {
		advanced := order
		advanced.State = "in_progress"
		err = saveWorkOrder(ctx, activity, order, advanced, "started")
	} else {
		err = org.advanceWorkOrder(ctx, order.ID, activity)
	}
	if err != nil {
		return result{}, err
	}
	if action == "block" {
		batch := make(notificationBatch)
		batch.add("task_blocked", "task", task.ID, order, &next, &order.OwnerMembershipID)
		if err := s.enqueueNotifications(ctx, org, activity.at, batch); err != nil {
			return result{}, err
		}
	}
	return org.updatedTaskResponse(ctx, order.ID, task.ID)
}

func (s *server) deleteTask(c *gin.Context, org *organisationScope) (result, error) {
	row, order, err := org.pathTask(c)
	if err != nil {
		return result{}, err
	}
	task := row.Task
	if !org.canManageOrder(order) {
		return result{}, forbidden.error()
	}
	version, err := versionQuery(c)
	if err != nil {
		return result{}, err
	}
	if version != task.Version {
		return result{}, stale.error()
	}
	ctx := c.Request.Context()
	if _, err := org.lockActiveProject(ctx, order.ProjectID); err != nil {
		return result{}, err
	}
	if order.State != "draft" || task.State != "to_do" {
		return result{}, lifecycle.error()
	}
	if err := org.lockWorkMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return result{}, err
	}
	activity := org.activity(commandTime())
	if err := s.deleteTaskChildren(ctx, org, activity, task); err != nil {
		return result{}, err
	}
	if err := org.queries.DeleteWorkTask(ctx, db.DeleteWorkTaskParams{OrganisationID: org.id, ID: task.ID}); err != nil {
		return result{}, err
	}
	if err := recordTask(ctx, activity, task, "deleted", taskValues(task), nil); err != nil {
		return result{}, err
	}
	if err := org.advanceWorkOrder(ctx, order.ID, activity); err != nil {
		return result{}, err
	}
	return result{status: http.StatusNoContent}, nil
}

func (s *server) deleteTaskChildren(ctx context.Context, org *organisationScope, activity activityWriter, task db.Task) error {
	ancestry := &activityAncestry{"task", task.ID, task.WorkOrderID}
	parent := parentKey{"task", task.ID}
	comments, err := org.queries.DeleteTaskComments(ctx, db.DeleteTaskCommentsParams{
		OrganisationID: org.id, TaskID: &task.ID,
	})
	if err != nil {
		return err
	}
	for _, comment := range comments {
		before := commentValues(comment, parent)
		if err := activity.recordWithAncestry(ctx, "comment", comment.ID, "deleted", before, nil, ancestry); err != nil {
			return err
		}
	}
	attachments, err := org.queries.DeleteTaskAttachments(ctx, db.DeleteTaskAttachmentsParams{
		OrganisationID: org.id, TaskID: &task.ID,
	})
	if err != nil {
		return err
	}
	for _, attachment := range attachments {
		before := attachmentValues(attachment, parent)
		if err := activity.recordWithAncestry(ctx, "attachment", attachment.ID, "deleted", before, nil, ancestry); err != nil {
			return err
		}
		if err := jobs.Enqueue(ctx, s.queue, org.tx, jobs.DeleteFile{ObjectKey: attachment.ObjectKey}); err != nil {
			return err
		}
	}
	return nil
}

func (org *organisationScope) advanceWorkOrder(ctx context.Context, id int64, activity activityWriter) error {
	return org.queries.AdvanceWorkOrder(ctx, db.AdvanceWorkOrderParams{
		OrganisationID: org.id, ID: id, UpdatedAt: activity.at,
	})
}

func (org *organisationScope) checkSchedule(ctx context.Context, task db.Task) error {
	if !task.ScheduledStart.Valid {
		return nil
	}
	overlap, err := org.queries.TaskScheduleOverlaps(ctx, db.TaskScheduleOverlapsParams{
		OrganisationID: org.id, ID: task.ID, AssigneeMembershipID: task.AssigneeMembershipID,
		ScheduledStart: task.ScheduledStart, ScheduledEnd: task.ScheduledEnd,
	})
	if err == nil && overlap {
		return scheduleOverlap.error()
	}
	return err
}

func (org *organisationScope) updatedTaskResponse(ctx context.Context, orderID, taskID int64) (result, error) {
	if _, err := org.visibleWorkOrder(ctx, orderID); err != nil {
		if isNotFound(err) {
			return result{status: http.StatusNoContent}, nil
		}
		return result{}, err
	}
	row, err := org.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: org.id, ID: taskID})
	if err != nil {
		return result{}, err
	}
	return ok(representTask(row.Task, row.AssigneeName)), nil
}

func saveTask(ctx context.Context, activity activityWriter, before, next db.Task, action string) error {
	if err := activity.queries.UpdateTask(ctx, db.UpdateTaskParams{
		OrganisationID: next.OrganisationID, ID: next.ID, AssigneeMembershipID: next.AssigneeMembershipID,
		Title: next.Title, Description: next.Description, Position: next.Position, EstimatedMinutes: next.EstimatedMinutes,
		HourlyRateMinor: next.HourlyRateMinor, ActualMinutes: next.ActualMinutes, State: next.State,
		ScheduledStart: next.ScheduledStart, ScheduledEnd: next.ScheduledEnd, LastReason: next.LastReason, UpdatedAt: activity.at,
	}); err != nil {
		return err
	}
	return recordTask(ctx, activity, next, action, taskValues(before), taskValues(next))
}

func recordTask(ctx context.Context, activity activityWriter, task db.Task, action string, before, after values) error {
	return activity.recordWithAncestry(ctx, "task", task.ID, action, before, after,
		&activityAncestry{"work_order", task.WorkOrderID, task.WorkOrderID})
}
