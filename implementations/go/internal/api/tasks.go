package api

import (
	"context"
	"net/http"
	"reflect"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s scope) pathTask(r *http.Request) (db.GetWorkTaskRow, db.WorkOrder, error) {
	id, err := pathID(r, "taskId")
	if err != nil {
		return db.GetWorkTaskRow{}, db.WorkOrder{}, err
	}
	ctx := r.Context()
	if s.workWrite {
		if err := s.lockTaskOrder(ctx, id); err != nil {
			return db.GetWorkTaskRow{}, db.WorkOrder{}, err
		}
	}
	task, err := visible(s.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: s.organisationID, ID: id}))
	if err != nil {
		return task, db.WorkOrder{}, err
	}
	order, err := s.visibleWorkOrder(ctx, task.Task.WorkOrderID)
	return task, order.WorkOrder, err
}

func (s *Server) listTasks(r *http.Request, sc scope) (response, error) {
	row, err := sc.pathWorkOrder(r)
	if err != nil {
		return response{}, err
	}
	paging, err := readPaging(r, false)
	if err != nil {
		return response{}, err
	}
	ctx, id := r.Context(), row.WorkOrder.ID
	total, err := sc.queries.CountWorkTasks(ctx, db.CountWorkTasksParams{OrganisationID: sc.organisationID, WorkOrderID: id})
	if err != nil {
		return response{}, err
	}
	rows, err := sc.queries.ListWorkTasks(ctx, db.ListWorkTasksParams{
		OrganisationID: sc.organisationID, WorkOrderID: id, PageLimit: paging.limit, PageOffset: paging.offset,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]taskView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representTask(row.Task, row.AssigneeName))
	}
	return response{status: http.StatusOK, body: page[taskView]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) getTask(r *http.Request, sc scope) (response, error) {
	task, _, err := sc.pathTask(r)
	if err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: representTask(task.Task, task.AssigneeName)}, nil
}

type taskEdit struct {
	assignee, details bool
}

func applyTaskFields(b *body, task *db.Task, create bool) (taskEdit, error) {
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
	details := len(b.values) > 0
	assign(&task.Title, b.string("title", create, name(160)))
	task.Description = b.nullableString("description", multiline(4000), task.Description)
	assign(&task.Position, b.integer("position", create, 1, 1_000_000))
	assign(&task.EstimatedMinutes, b.integer("estimatedMinutes", create, 0, maxMinutes))
	assign(&task.HourlyRateMinor, b.amount("hourlyRateMinor", create, maxRate))
	if err := b.finish(); err != nil {
		return taskEdit{}, err
	}
	if (!create && !assignee && !start && !end && !details) || start != end ||
		task.ScheduledStart.Valid != task.ScheduledEnd.Valid ||
		(task.ScheduledStart.Valid && (task.AssigneeMembershipID == nil || !task.ScheduledStart.Time.Before(task.ScheduledEnd.Time))) {
		return taskEdit{}, invalidCombination()
	}
	return taskEdit{assignee: assignee, details: details}, nil
}

func (s *Server) createTask(r *http.Request, sc scope) (response, error) {
	row, err := sc.pathWorkOrder(r)
	if err != nil {
		return response{}, err
	}
	order := row.WorkOrder
	if !sc.canManageOrder(order) {
		return response{}, forbidden.with()
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	var input db.Task
	if _, err := applyTaskFields(b, &input, true); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	var assignee db.GetMembershipRow
	if input.AssigneeMembershipID != nil {
		assignee, err = sc.workMembership(ctx, *input.AssigneeMembershipID)
		if err != nil {
			return response{}, err
		}
	}
	project, err := sc.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return response{}, err
	}
	if !openWorkOrder(order.State) {
		return response{}, lifecycle.with()
	}
	if input.AssigneeMembershipID != nil {
		if err := sc.lockWorkMemberships(ctx, input.AssigneeMembershipID); err != nil {
			return response{}, err
		}
		if err := checkEligibility(assignee, "be_assigned_tasks"); err != nil {
			return response{}, err
		}
	}
	if order.ApprovedAt.Valid {
		if err := sc.checkBudget(ctx, order.ProjectID, project.BudgetMinor, value(input.EstimatedMinutes, input.HourlyRateMinor), nil); err != nil {
			return response{}, err
		}
	}
	if err := sc.checkSchedule(ctx, input); err != nil {
		return response{}, err
	}
	at := s.clock.now()
	task, err := sc.queries.CreateTask(ctx, db.CreateTaskParams{
		OrganisationID: sc.organisationID, WorkOrderID: order.ID, AssigneeMembershipID: input.AssigneeMembershipID,
		Title: input.Title, Description: input.Description, Position: input.Position, EstimatedMinutes: input.EstimatedMinutes,
		HourlyRateMinor: input.HourlyRateMinor, ScheduledStart: input.ScheduledStart, ScheduledEnd: input.ScheduledEnd, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := recordTask(ctx, sc.activity(at), task, "created", nil, taskValues(task)); err != nil {
		return response{}, err
	}
	if err := sc.advanceWorkOrder(ctx, order.ID, sc.activity(at)); err != nil {
		return response{}, err
	}
	batch := make(notificationBatch)
	batch.add("task_assigned", "task", task.ID, order, &task, task.AssigneeMembershipID)
	if err := s.enqueueNotifications(ctx, sc, at, batch); err != nil {
		return response{}, err
	}
	return response{status: http.StatusCreated, body: representTask(task, assignee.UserName), location: sc.workLocation("tasks", task.ID)}, nil
}

func (s *Server) updateTask(r *http.Request, sc scope) (response, error) {
	row, order, err := sc.pathTask(r)
	if err != nil {
		return response{}, err
	}
	if !sc.canManageOrder(order) {
		return response{}, forbidden.with()
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	version := b.version()
	task, next := row.Task, row.Task
	edit, err := applyTaskFields(b, &next, false)
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	var assignee db.GetMembershipRow
	if edit.assignee && next.AssigneeMembershipID != nil {
		assignee, err = sc.workMembership(ctx, *next.AssigneeMembershipID)
		if err != nil {
			return response{}, err
		}
	}
	if version != task.Version {
		return response{}, stale.with()
	}
	project, err := sc.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return response{}, err
	}
	if !openWorkOrder(order.State) || (task.State != "to_do" &&
		((task.State != "in_progress" && task.State != "blocked") || edit.details || next.AssigneeMembershipID == nil)) {
		return response{}, lifecycle.with()
	}
	assigneeChanged := !reflect.DeepEqual(task.AssigneeMembershipID, next.AssigneeMembershipID)
	scheduleChanged := assigneeChanged || task.ScheduledStart != next.ScheduledStart || task.ScheduledEnd != next.ScheduledEnd
	if scheduleChanged {
		if err := sc.lockWorkMemberships(ctx, task.AssigneeMembershipID, next.AssigneeMembershipID); err != nil {
			return response{}, err
		}
		if assigneeChanged && next.AssigneeMembershipID != nil {
			if err := checkEligibility(assignee, "be_assigned_tasks"); err != nil {
				return response{}, err
			}
		}
	}
	if order.ApprovedAt.Valid && (task.EstimatedMinutes != next.EstimatedMinutes || task.HourlyRateMinor != next.HourlyRateMinor) {
		delta := value(next.EstimatedMinutes, next.HourlyRateMinor) - value(task.EstimatedMinutes, task.HourlyRateMinor)
		if err := sc.checkBudget(ctx, order.ProjectID, project.BudgetMinor, delta, nil); err != nil {
			return response{}, err
		}
	}
	if scheduleChanged {
		if err := sc.checkSchedule(ctx, next); err != nil {
			return response{}, err
		}
	}
	if reflect.DeepEqual(task, next) {
		return response{status: http.StatusOK, body: representTask(task, row.AssigneeName)}, nil
	}
	activity := sc.activity(s.clock.now())
	if err := saveTask(ctx, activity, task, next, "updated"); err != nil {
		return response{}, err
	}
	if err := sc.advanceWorkOrder(ctx, order.ID, activity); err != nil {
		return response{}, err
	}
	if assigneeChanged {
		batch := make(notificationBatch)
		batch.add("task_unassigned", "task", next.ID, order, &next, task.AssigneeMembershipID)
		batch.add("task_assigned", "task", next.ID, order, &next, next.AssigneeMembershipID)
		if err := s.enqueueNotifications(ctx, sc, activity.at, batch); err != nil {
			return response{}, err
		}
	}
	return sc.updatedTaskResponse(ctx, order.ID, task.ID)
}

func (s *Server) transitionTask(r *http.Request, sc scope) (response, error) {
	row, order, err := sc.pathTask(r)
	if err != nil {
		return response{}, err
	}
	task := row.Task
	b, action, version, err := transitionBody(r, taskActions, func(action string) error {
		if sc.canManageOrder(order) || (action != "cancel" && task.AssigneeMembershipID != nil && *task.AssigneeMembershipID == sc.actor.ID) {
			return nil
		}
		return forbidden.with()
	})
	if err != nil {
		return response{}, err
	}
	var reason *string
	var actual *int32
	switch action {
	case "block", "cancel":
		reason = b.string("reason", true, multiline(500))
	case "finish":
		actual = b.integer("actualMinutes", true, 0, maxMinutes)
	}
	if err := b.finish(); err != nil {
		return response{}, err
	}
	if version != task.Version {
		return response{}, stale.with()
	}
	ctx := r.Context()
	if _, err := sc.lockActiveProject(ctx, order.ProjectID); err != nil {
		return response{}, err
	}
	if !openWorkOrder(order.State) || (order.State == "draft" && (action != "cancel" || task.State != "to_do")) {
		return response{}, lifecycle.with()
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
		return response{}, lifecycle.with()
	}
	if err := sc.lockWorkMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return response{}, err
	}
	activity := sc.activity(s.clock.now())
	next := task
	next.State, next.ActualMinutes = newState, actual
	if reason != nil {
		next.LastReason = reason
	}
	if err := saveTask(ctx, activity, task, next, activityAction); err != nil {
		return response{}, err
	}
	if action == "start" && order.State == "approved" {
		advanced := order
		advanced.State = "in_progress"
		err = saveWorkOrder(ctx, activity, order, advanced, "started")
	} else {
		err = sc.advanceWorkOrder(ctx, order.ID, activity)
	}
	if err != nil {
		return response{}, err
	}
	if action == "block" {
		batch := make(notificationBatch)
		batch.add("task_blocked", "task", task.ID, order, &next, &order.OwnerMembershipID)
		if err := s.enqueueNotifications(ctx, sc, activity.at, batch); err != nil {
			return response{}, err
		}
	}
	return sc.updatedTaskResponse(ctx, order.ID, task.ID)
}

func (s *Server) deleteTask(r *http.Request, sc scope) (response, error) {
	row, order, err := sc.pathTask(r)
	if err != nil {
		return response{}, err
	}
	task := row.Task
	if !sc.canManageOrder(order) {
		return response{}, forbidden.with()
	}
	version, err := deleteVersion(r)
	if err != nil {
		return response{}, err
	}
	if version != task.Version {
		return response{}, stale.with()
	}
	ctx := r.Context()
	if _, err := sc.lockActiveProject(ctx, order.ProjectID); err != nil {
		return response{}, err
	}
	if order.State != "draft" || task.State != "to_do" {
		return response{}, lifecycle.with()
	}
	if err := sc.lockWorkMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return response{}, err
	}
	activity := sc.activity(s.clock.now())
	if err := s.deleteTaskChildren(ctx, sc, activity, task); err != nil {
		return response{}, err
	}
	if err := sc.queries.DeleteWorkTask(ctx, db.DeleteWorkTaskParams{OrganisationID: sc.organisationID, ID: task.ID}); err != nil {
		return response{}, err
	}
	if err := recordTask(ctx, activity, task, "deleted", taskValues(task), nil); err != nil {
		return response{}, err
	}
	if err := sc.advanceWorkOrder(ctx, order.ID, activity); err != nil {
		return response{}, err
	}
	return response{status: http.StatusNoContent}, nil
}

func (s *Server) deleteTaskChildren(ctx context.Context, sc scope, activity activityWriter, task db.Task) error {
	ancestry := &activityAncestry{"task", task.ID, task.WorkOrderID}
	parent := parentKey{"task", task.ID}
	comments, err := sc.queries.DeleteTaskComments(ctx, db.DeleteTaskCommentsParams{
		OrganisationID: sc.organisationID, TaskID: &task.ID,
	})
	if err != nil {
		return err
	}
	for _, comment := range comments {
		if err := activity.recordWithAncestry(ctx, "comment", comment.ID, "deleted", commentValues(comment, parent), nil, ancestry); err != nil {
			return err
		}
	}
	attachments, err := sc.queries.DeleteTaskAttachments(ctx, db.DeleteTaskAttachmentsParams{
		OrganisationID: sc.organisationID, TaskID: &task.ID,
	})
	if err != nil {
		return err
	}
	for _, attachment := range attachments {
		if err := activity.recordWithAncestry(ctx, "attachment", attachment.ID, "deleted", attachmentValues(attachment, parent), nil, ancestry); err != nil {
			return err
		}
		if err := jobs.Enqueue(ctx, s.queue, sc.tx, jobs.DeleteFile{ObjectKey: attachment.ObjectKey}); err != nil {
			return err
		}
	}
	return nil
}

func (s scope) advanceWorkOrder(ctx context.Context, id int64, activity activityWriter) error {
	return s.queries.AdvanceWorkOrder(ctx, db.AdvanceWorkOrderParams{
		OrganisationID: s.organisationID, ID: id, UpdatedAt: activity.at,
	})
}

func (s scope) checkSchedule(ctx context.Context, task db.Task) error {
	if !task.ScheduledStart.Valid {
		return nil
	}
	overlap, err := s.queries.TaskScheduleOverlaps(ctx, db.TaskScheduleOverlapsParams{
		OrganisationID: s.organisationID, ID: task.ID, AssigneeMembershipID: task.AssigneeMembershipID,
		ScheduledStart: task.ScheduledStart, ScheduledEnd: task.ScheduledEnd,
	})
	if err == nil && overlap {
		return scheduleOverlap.with()
	}
	return err
}

func (s scope) updatedTaskResponse(ctx context.Context, orderID, taskID int64) (response, error) {
	if _, err := s.visibleWorkOrder(ctx, orderID); err != nil {
		if isNotFound(err) {
			return response{status: http.StatusNoContent}, nil
		}
		return response{}, err
	}
	row, err := s.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: s.organisationID, ID: taskID})
	if err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: representTask(row.Task, row.AssigneeName)}, nil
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

func recordTask(ctx context.Context, activity activityWriter, task db.Task, action string, before, after activityValues) error {
	return activity.recordWithAncestry(ctx, "task", task.ID, action, before, after,
		&activityAncestry{"work_order", task.WorkOrderID, task.WorkOrderID})
}
