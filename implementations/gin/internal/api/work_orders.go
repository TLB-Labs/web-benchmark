package api

import (
	"context"
	"net/http"
	"reflect"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgtype"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (org *organisationScope) workDate(ctx context.Context, asOf time.Time) (pgtype.Date, error) {
	organisation, err := org.queries.OrganisationByID(ctx, org.id)
	if err != nil {
		return pgtype.Date{}, err
	}
	zone, err := time.LoadLocation(organisation.TimeZone)
	if err != nil {
		return pgtype.Date{}, err
	}
	year, month, day := asOf.In(zone).Date()
	return pgtype.Date{Time: time.Date(year, month, day, 0, 0, 0, 0, time.UTC), Valid: true}, nil
}

func (s *server) listWorkOrders(c *gin.Context, org *organisationScope) (result, error) {
	allowed := paginationRules()
	boolean := queryEnum("true", "false")
	allowed["state"], allowed["priority"] = queryEnum(workOrderStates...), queryEnum(workPriorities...)
	allowed["includeArchived"], allowed["overdue"] = boolean, boolean
	allowed["projectId"], allowed["ownerId"], allowed["assigneeId"] = queryID, queryID, queryID
	allowed["q"] = searchCheck
	query, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	today, err := org.workDate(ctx, s.clock.Observe())
	if err != nil {
		return result{}, err
	}
	paging := readPagination(query)
	var overdue *bool
	if query.Has("overdue") {
		overdue = new(query.Get("overdue") == "true")
	}
	filters := db.CountWorkOrdersParams{
		OrganisationID: org.id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
		IncludeArchived: query.Get("includeArchived") == "true", ProjectFilter: optionalID(query.Get("projectId")),
		OwnerFilter: optionalID(query.Get("ownerId")), AssigneeFilter: optionalID(query.Get("assigneeId")),
		StateFilter: optionalText(query.Get("state")), PriorityFilter: optionalText(query.Get("priority")),
		OverdueFilter: overdue, Today: today, Search: likeSearch(query.Get("q")),
		NumberFilter: optionalID(strings.Trim(query.Get("q"), " ")),
	}
	total, err := org.queries.CountWorkOrders(ctx, filters)
	if err != nil {
		return result{}, err
	}
	rows, err := org.queries.ListWorkOrders(ctx, db.ListWorkOrdersParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		IncludeArchived: filters.IncludeArchived, ProjectFilter: filters.ProjectFilter,
		OwnerFilter: filters.OwnerFilter, AssigneeFilter: filters.AssigneeFilter,
		StateFilter: filters.StateFilter, PriorityFilter: filters.PriorityFilter, OverdueFilter: filters.OverdueFilter,
		Today: filters.Today, Search: filters.Search, NumberFilter: filters.NumberFilter,
		PageLimit: paging.Limit, PageOffset: paging.Offset,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]workOrderSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, workOrderSummary{
			representOrderFields(row.WorkOrder, row.OwnerName, today), reference{decimalID(row.WorkOrder.ProjectID), row.ProjectName},
		})
	}
	return ok(page[workOrderSummary]{pagination: paging, Items: items, Total: total}), nil
}

func (s *server) workOrderResponse(ctx context.Context, org *organisationScope, row db.GetVisibleWorkOrderRow, status int, location string) (result, error) {
	order := row.WorkOrder
	rollup, err := org.workOrderRollup(ctx, order.ID)
	if err != nil {
		return result{}, err
	}
	tasks, err := org.queries.ListWorkTasks(ctx, db.ListWorkTasksParams{
		OrganisationID: org.id, WorkOrderID: order.ID, PageLimit: 10,
	})
	if err != nil {
		return result{}, err
	}
	today, err := org.workDate(ctx, s.clock.Observe())
	if err != nil {
		return result{}, err
	}
	preview := make([]taskPreview, 0, len(tasks))
	for _, task := range tasks {
		preview = append(preview, taskPreview{decimalID(task.Task.ID), representTaskFields(task.Task, task.AssigneeName)})
	}
	view := workOrderView{
		workOrderFields: representOrderFields(order, row.OwnerName, today),
		Project: workOrderProject{
			reference{decimalID(order.ProjectID), row.ProjectName}, reference{decimalID(row.CustomerID), row.CustomerName},
		},
		Description: order.Description, LastReason: order.LastReason, ClosedAt: nullableInstant(order.ClosedAt),
		Estimated: rollup.Estimated, Actual: rollup.Actual, Progress: progress(rollup.Done, rollup.Eligible), TaskPreview: preview,
	}
	return result{status: status, location: location, value: view}, nil
}

func (org *organisationScope) workOrderRollup(ctx context.Context, id int64) (db.GetWorkOrderRollupRow, error) {
	return org.queries.GetWorkOrderRollup(ctx, db.GetWorkOrderRollupParams{OrganisationID: org.id, WorkOrderID: id})
}

func (org *organisationScope) pathWorkOrder(c *gin.Context) (db.GetVisibleWorkOrderRow, error) {
	id, err := pathID(c, "workOrderId")
	if err != nil {
		return db.GetVisibleWorkOrderRow{}, err
	}
	ctx := c.Request.Context()
	if org.workWrite {
		if err := org.lockOrder(ctx, id); err != nil {
			return db.GetVisibleWorkOrderRow{}, err
		}
	}
	return org.visibleWorkOrder(ctx, id)
}

func (s *server) getWorkOrder(c *gin.Context, org *organisationScope) (result, error) {
	order, err := org.pathWorkOrder(c)
	if err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	return s.workOrderResponse(c.Request.Context(), org, order, http.StatusOK, "")
}

func readWorkOrderFields(b *object, order *db.WorkOrder, create bool) *int64 {
	assign(&order.Title, b.text("title", create, workName))
	order.Description = b.nullableString("description", multiline(4000), order.Description)
	assign(&order.Priority, b.text("priority", false, oneOf(workPriorities...)))
	if b.has("dueDate") {
		order.DueDate = b.date("dueDate")
	}
	return b.id("ownerId", create)
}

func (s *server) createWorkOrder(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("manage_work_orders"); err != nil {
		return result{}, err
	}
	input := db.WorkOrder{Priority: "normal"}
	var ownerID, projectID *int64
	if err := bindWorkJSON(c, func(body *object) {
		ownerID = readWorkOrderFields(body, &input, true)
		projectID = body.id("projectId", true)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	if _, err := org.visibleProject(ctx, *projectID); err != nil {
		return result{}, err
	}
	owner, err := org.workMembership(ctx, *ownerID)
	if err != nil {
		return result{}, err
	}
	if _, err := org.lockActiveProject(ctx, *projectID); err != nil {
		return result{}, err
	}
	if err := org.lockWorkMemberships(ctx, ownerID); err != nil {
		return result{}, err
	}
	if err := checkEligibility(owner, "own_work_orders"); err != nil {
		return result{}, err
	}
	at := commandTime()
	number, err := org.queries.AllocateWorkOrderNumber(ctx, db.AllocateWorkOrderNumberParams{
		OrganisationID: org.id, UpdatedAt: at,
	})
	if err != nil {
		return result{}, err
	}
	order, err := org.queries.CreateWorkOrder(ctx, db.CreateWorkOrderParams{
		OrganisationID: org.id, ProjectID: *projectID, OwnerMembershipID: *ownerID, Number: number,
		Title: input.Title, Description: input.Description, Priority: input.Priority, DueDate: input.DueDate, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := recordWorkOrder(org.activity(at), ctx, order, "created", nil); err != nil {
		return result{}, err
	}
	if !org.seesAllWork() && *ownerID != org.actor.ID {
		return result{status: http.StatusCreated}, nil
	}
	row, err := org.visibleWorkOrder(ctx, order.ID)
	if err != nil {
		return result{}, err
	}
	return s.workOrderResponse(ctx, org, row, http.StatusCreated, org.workLocation("work-orders", order.ID))
}

func (s *server) updateWorkOrder(c *gin.Context, org *organisationScope) (result, error) {
	row, err := org.pathWorkOrder(c)
	if err != nil {
		return result{}, err
	}
	order := row.WorkOrder
	if !org.canManageOrder(order) {
		return result{}, forbidden.error()
	}
	next := order
	var version int32
	var ownerID *int64
	if err := bindWorkJSON(c, func(body *object) {
		version = body.version()
		hasEdits := len(body.fields) > 0
		ownerID = readWorkOrderFields(body, &next, false)
		body.requireChange(hasEdits)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	var owner db.MembershipByIDRow
	if ownerID != nil {
		owner, err = org.workMembership(ctx, *ownerID)
		if err != nil {
			return result{}, err
		}
		next.OwnerMembershipID = *ownerID
	}
	if version != order.Version {
		return result{}, stale.error()
	}
	if _, err := org.lockActiveProject(ctx, order.ProjectID); err != nil {
		return result{}, err
	}
	if !openWorkOrder(order.State) {
		return result{}, lifecycle.error()
	}
	if next.OwnerMembershipID != order.OwnerMembershipID {
		if err := org.lockWorkMemberships(ctx, &order.OwnerMembershipID, ownerID); err != nil {
			return result{}, err
		}
		if err := checkEligibility(owner, "own_work_orders"); err != nil {
			return result{}, err
		}
	}
	if reflect.DeepEqual(order, next) {
		return s.workOrderResponse(ctx, org, row, http.StatusOK, "")
	}
	at := commandTime()
	if err := saveWorkOrder(ctx, org.activity(at), order, next, "updated"); err != nil {
		return result{}, err
	}
	if next.OwnerMembershipID != order.OwnerMembershipID {
		batch := make(notificationBatch)
		batch.add("work_order_owner_changed", "work_order", next.ID, next, nil, &next.OwnerMembershipID)
		if err := s.enqueueNotifications(ctx, org, at, batch); err != nil {
			return result{}, err
		}
	}
	return s.updatedWorkOrderResponse(ctx, org, order.ID)
}

func (s *server) transitionWorkOrder(c *gin.Context, org *organisationScope) (result, error) {
	row, err := org.pathWorkOrder(c)
	if err != nil {
		return result{}, err
	}
	order := row.WorkOrder
	var reason *string
	var taskIDs []int64
	action, version, err := bindTransition(c, orderActions, func(action string) error {
		switch action {
		case "approve":
			return org.require("approve_work_orders")
		case "sign_off", "refuse_sign_off":
			return org.require("sign_off_work_orders")
		case "cancel":
			return org.require("manage_work_orders")
		case "complete":
			if !org.canManageOrder(order) {
				return forbidden.error()
			}
		}
		return nil
	}, func(body *object, action string) {
		if action == "cancel" || action == "refuse_sign_off" {
			reason = body.text("reason", true, multiline(500))
		}
		if action == "refuse_sign_off" {
			taskIDs = body.taskIDs()
		}
	})
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	var selected []db.Task
	if action == "refuse_sign_off" {
		selected, err = org.queries.GetVisibleTasksByID(ctx, db.GetVisibleTasksByIDParams{
			OrganisationID: org.id, TaskIds: taskIDs, AllWork: org.seesAllWork(), ActorID: org.actor.ID,
		})
		if err != nil {
			return result{}, err
		}
		if len(selected) != len(taskIDs) {
			return result{}, notFound.error()
		}
	}
	if version != order.Version {
		return result{}, stale.error()
	}
	project, err := org.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return result{}, err
	}
	activity := org.activity(commandTime())
	next := order
	batch := make(notificationBatch)
	var activityAction string
	switch action {
	case "approve":
		if order.State != "draft" {
			return result{}, lifecycle.error()
		}
		rollup, err := org.workOrderRollup(ctx, order.ID)
		if err != nil {
			return result{}, err
		}
		if rollup.Estimated == "0" {
			return result{}, lifecycle.error()
		}
		if err := org.checkBudget(ctx, order.ProjectID, project.BudgetMinor, 0, &order.ID); err != nil {
			return result{}, err
		}
		next.State, activityAction = "approved", "approved"
		if !next.ApprovedAt.Valid {
			next.ApprovedAt = pgtype.Timestamptz{Time: activity.at, Valid: true}
		}
		batch.add("work_order_approved", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "complete":
		if order.State != "in_progress" {
			return result{}, lifecycle.error()
		}
		rollup, err := org.workOrderRollup(ctx, order.ID)
		if err != nil {
			return result{}, err
		}
		if rollup.Done == 0 || rollup.Unfinished != 0 {
			return result{}, lifecycle.error()
		}
		next.State, activityAction = "completed", "completed"
		signatories, err := org.queries.WorkOrderSignatories(ctx, org.id)
		if err != nil {
			return result{}, err
		}
		for _, memberID := range signatories {
			batch.add("work_order_completed", "work_order", order.ID, next, nil, &memberID)
		}
	case "sign_off":
		if order.State != "completed" {
			return result{}, lifecycle.error()
		}
		next.State, activityAction = "closed", "signed_off"
		next.ClosedAt = pgtype.Timestamptz{Time: activity.at, Valid: true}
		batch.add("work_order_signed_off", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "refuse_sign_off":
		if order.State != "completed" || slices.ContainsFunc(selected, func(task db.Task) bool {
			return task.WorkOrderID != order.ID || task.State != "done"
		}) {
			return result{}, lifecycle.error()
		}
		if err := org.cascadeOrderTasks(ctx, activity, selected, "reopened", "in_progress", reason); err != nil {
			return result{}, err
		}
		next.State, next.LastReason, activityAction = "in_progress", reason, "refused_sign_off"
		for _, task := range selected {
			batch.add("task_reopened", "task", task.ID, next, &task, task.AssigneeMembershipID)
		}
		batch.add("work_order_sign_off_refused", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "cancel":
		if !openWorkOrder(order.State) {
			return result{}, lifecycle.error()
		}
		unfinished, err := org.queries.ListUnfinishedTasks(ctx, db.ListUnfinishedTasksParams{
			OrganisationID: org.id, WorkOrderID: order.ID,
		})
		if err != nil {
			return result{}, err
		}
		if err := org.cascadeOrderTasks(ctx, activity, unfinished, "cancelled", "cancelled", reason); err != nil {
			return result{}, err
		}
		next.State, next.LastReason, activityAction = "cancelled", reason, "cancelled"
		recipients := []*int64{&order.OwnerMembershipID}
		for _, task := range unfinished {
			recipients = append(recipients, task.AssigneeMembershipID)
		}
		batch.add("work_order_cancelled", "work_order", order.ID, next, nil, recipients...)
	}
	if err := saveWorkOrder(ctx, activity, order, next, activityAction); err != nil {
		return result{}, err
	}
	if err := s.enqueueNotifications(ctx, org, activity.at, batch); err != nil {
		return result{}, err
	}
	return s.updatedWorkOrderResponse(ctx, org, order.ID)
}

func (org *organisationScope) cascadeOrderTasks(ctx context.Context, activity activityWriter, tasks []db.Task, action, state string, reason *string) error {
	ids := make([]*int64, 0, len(tasks))
	for _, task := range tasks {
		ids = append(ids, task.AssigneeMembershipID)
	}
	if err := org.lockWorkMemberships(ctx, ids...); err != nil {
		return err
	}
	for _, task := range tasks {
		next := task
		next.State, next.LastReason = state, reason
		if action == "reopened" {
			next.ScheduledStart, next.ScheduledEnd = pgtype.Timestamptz{}, pgtype.Timestamptz{}
			next.ActualMinutes = nil
		}
		if err := saveTask(ctx, activity, task, next, action); err != nil {
			return err
		}
	}
	return nil
}

func (s *server) updatedWorkOrderResponse(ctx context.Context, org *organisationScope, id int64) (result, error) {
	row, err := org.visibleWorkOrder(ctx, id)
	if isNotFound(err) {
		return result{status: http.StatusNoContent}, nil
	}
	if err != nil {
		return result{}, err
	}
	return s.workOrderResponse(ctx, org, row, http.StatusOK, "")
}

func checkEligibility(member db.MembershipByIDRow, permission string) error {
	if member.Membership.State != "active" || !slices.Contains(member.Grants, permission) {
		return assignmentIneligible.error()
	}
	return nil
}

func saveWorkOrder(ctx context.Context, activity activityWriter, before, next db.WorkOrder, action string) error {
	if err := activity.queries.UpdateWorkOrder(ctx, db.UpdateWorkOrderParams{
		OrganisationID: next.OrganisationID, ID: next.ID, OwnerMembershipID: next.OwnerMembershipID,
		Title: next.Title, Description: next.Description, Priority: next.Priority, DueDate: next.DueDate,
		State: next.State, LastReason: next.LastReason, ApprovedAt: next.ApprovedAt, ClosedAt: next.ClosedAt, UpdatedAt: activity.at,
	}); err != nil {
		return err
	}
	return recordWorkOrder(activity, ctx, next, action, workOrderValues(before))
}

func recordWorkOrder(activity activityWriter, ctx context.Context, order db.WorkOrder, action string, before values) error {
	return activity.recordWithAncestry(ctx, "work_order", order.ID, action, before, workOrderValues(order),
		&activityAncestry{"project", order.ProjectID, order.ID})
}

// The order lock protects task positions, the order version and cascades.
func (org *organisationScope) lockOrder(ctx context.Context, id int64) error {
	_, err := org.queries.LockWorkOrder(ctx, db.LockWorkOrderParams{OrganisationID: org.id, ID: id})
	return visibleRecord(err)
}

func (org *organisationScope) lockTaskOrder(ctx context.Context, id int64) error {
	_, err := org.queries.LockTaskWorkOrder(ctx, db.LockTaskWorkOrderParams{OrganisationID: org.id, ID: id})
	return visibleRecord(err)
}
