package api

import (
	"context"
	"net/http"
	"reflect"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgtype"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (sc scope) workDate(ctx context.Context, asOf time.Time) (pgtype.Date, error) {
	org, err := sc.queries.GetOrganisation(ctx, sc.organisationID)
	if err != nil {
		return pgtype.Date{}, err
	}
	zone, err := time.LoadLocation(org.TimeZone)
	if err != nil {
		return pgtype.Date{}, err
	}
	year, month, day := asOf.In(zone).Date()
	return pgtype.Date{Time: time.Date(year, month, day, 0, 0, 0, 0, time.UTC), Valid: true}, nil
}

func (s *Server) listWorkOrders(r *http.Request, sc scope) (response, error) {
	allowed := pagingFields()
	boolean := queryEnum("true", "false")
	allowed["state"], allowed["priority"] = queryEnum(workOrderStates...), queryEnum(workPriorities...)
	allowed["includeArchived"], allowed["overdue"] = boolean, boolean
	allowed["projectId"], allowed["ownerId"], allowed["assigneeId"] = queryID, queryID, queryID
	allowed["q"] = searchCheck
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	today, err := sc.workDate(ctx, s.clock.BusinessNow())
	if err != nil {
		return response{}, err
	}
	paging := pageParameters(values)
	var overdue *bool
	if text, present := values["overdue"]; present {
		overdue = new(text == "true")
	}
	filters := db.CountWorkOrdersParams{
		OrganisationID: sc.organisationID, ActorID: sc.actor.ID, AllWork: sc.seesAllWork(),
		IncludeArchived: values["includeArchived"] == "true", ProjectFilter: optionalID(values["projectId"]),
		OwnerFilter: optionalID(values["ownerId"]), AssigneeFilter: optionalID(values["assigneeId"]),
		StateFilter: optionalText(values["state"]), PriorityFilter: optionalText(values["priority"]),
		OverdueFilter: overdue, Today: today, Search: likeSearch(values["q"]),
		NumberFilter: optionalID(strings.Trim(values["q"], " ")),
	}
	total, err := sc.queries.CountWorkOrders(ctx, filters)
	if err != nil {
		return response{}, err
	}
	rows, err := sc.queries.ListWorkOrders(ctx, db.ListWorkOrdersParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		IncludeArchived: filters.IncludeArchived, ProjectFilter: filters.ProjectFilter,
		OwnerFilter: filters.OwnerFilter, AssigneeFilter: filters.AssigneeFilter,
		StateFilter: filters.StateFilter, PriorityFilter: filters.PriorityFilter, OverdueFilter: filters.OverdueFilter,
		Today: filters.Today, Search: filters.Search, NumberFilter: filters.NumberFilter,
		PageLimit: paging.limit, PageOffset: paging.offset,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]workOrderSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, workOrderSummary{
			representOrderFields(row.WorkOrder, row.OwnerName, today), reference{publicID(row.WorkOrder.ProjectID), row.ProjectName},
		})
	}
	return response{status: http.StatusOK, body: page[workOrderSummary]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) workOrderResponse(ctx context.Context, sc scope, row db.GetVisibleWorkOrderRow, status int, location string) (response, error) {
	order := row.WorkOrder
	rollup, err := sc.workOrderRollup(ctx, order.ID)
	if err != nil {
		return response{}, err
	}
	tasks, err := sc.queries.ListWorkTasks(ctx, db.ListWorkTasksParams{
		OrganisationID: sc.organisationID, WorkOrderID: order.ID, PageLimit: 10,
	})
	if err != nil {
		return response{}, err
	}
	today, err := sc.workDate(ctx, s.clock.BusinessNow())
	if err != nil {
		return response{}, err
	}
	preview := make([]taskPreview, 0, len(tasks))
	for _, task := range tasks {
		preview = append(preview, taskPreview{publicID(task.Task.ID), representTaskFields(task.Task, task.AssigneeName)})
	}
	view := workOrderView{
		workOrderFields: representOrderFields(order, row.OwnerName, today),
		Project: workOrderProject{
			reference{publicID(order.ProjectID), row.ProjectName}, reference{publicID(row.CustomerID), row.CustomerName},
		},
		Description: order.Description, LastReason: order.LastReason, ClosedAt: nullableInstant(order.ClosedAt),
		Estimated: rollup.Estimated, Actual: rollup.Actual, Progress: progress(rollup.Done, rollup.Eligible), TaskPreview: preview,
	}
	return response{status: status, location: location, body: view}, nil
}

func (s scope) workOrderRollup(ctx context.Context, id int64) (db.GetWorkOrderRollupRow, error) {
	return s.queries.GetWorkOrderRollup(ctx, db.GetWorkOrderRollupParams{OrganisationID: s.organisationID, WorkOrderID: id})
}

func (s scope) pathWorkOrder(r *http.Request) (db.GetVisibleWorkOrderRow, error) {
	id, err := pathID(r, "workOrderId")
	if err != nil {
		return db.GetVisibleWorkOrderRow{}, err
	}
	ctx := r.Context()
	if s.workWrite {
		if err := s.lockOrder(ctx, id); err != nil {
			return db.GetVisibleWorkOrderRow{}, err
		}
	}
	return s.visibleWorkOrder(ctx, id)
}

func (s *Server) getWorkOrder(r *http.Request, sc scope) (response, error) {
	order, err := sc.pathWorkOrder(r)
	if err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	return s.workOrderResponse(r.Context(), sc, order, http.StatusOK, "")
}

func readWorkOrderFields(b *body, order *db.WorkOrder, create bool) *int64 {
	assign(&order.Title, b.string("title", create, name(160)))
	order.Description = b.nullableString("description", multiline(4000), order.Description)
	assign(&order.Priority, b.string("priority", false, enum(workPriorities...)))
	if b.has("dueDate") {
		order.DueDate = b.date("dueDate")
	}
	return b.id("ownerId", create)
}

func (s *Server) createWorkOrder(r *http.Request, sc scope) (response, error) {
	if err := sc.require("manage_work_orders"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	input := db.WorkOrder{Priority: "normal"}
	ownerID := readWorkOrderFields(b, &input, true)
	projectID := b.id("projectId", true)
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	if _, err := sc.visibleProject(ctx, *projectID); err != nil {
		return response{}, err
	}
	owner, err := sc.workMembership(ctx, *ownerID)
	if err != nil {
		return response{}, err
	}
	if _, err := sc.lockActiveProject(ctx, *projectID); err != nil {
		return response{}, err
	}
	if err := sc.lockWorkMemberships(ctx, ownerID); err != nil {
		return response{}, err
	}
	if err := checkEligibility(owner, "own_work_orders"); err != nil {
		return response{}, err
	}
	at := s.clock.now()
	number, err := sc.queries.AllocateWorkOrderNumber(ctx, db.AllocateWorkOrderNumberParams{
		OrganisationID: sc.organisationID, UpdatedAt: at,
	})
	if err != nil {
		return response{}, err
	}
	order, err := sc.queries.CreateWorkOrder(ctx, db.CreateWorkOrderParams{
		OrganisationID: sc.organisationID, ProjectID: *projectID, OwnerMembershipID: *ownerID, Number: number,
		Title: input.Title, Description: input.Description, Priority: input.Priority, DueDate: input.DueDate, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := recordWorkOrder(sc.activity(at), ctx, order, "created", nil); err != nil {
		return response{}, err
	}
	if !sc.seesAllWork() && *ownerID != sc.actor.ID {
		return response{status: http.StatusCreated}, nil
	}
	row, err := sc.visibleWorkOrder(ctx, order.ID)
	if err != nil {
		return response{}, err
	}
	return s.workOrderResponse(ctx, sc, row, http.StatusCreated, sc.workLocation("work-orders", order.ID))
}

func (s *Server) updateWorkOrder(r *http.Request, sc scope) (response, error) {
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
	version := b.version()
	hasEdits := len(b.values) > 0
	next := order
	ownerID := readWorkOrderFields(b, &next, false)
	b.patchHasChange(hasEdits)
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	var owner db.GetMembershipRow
	if ownerID != nil {
		owner, err = sc.workMembership(ctx, *ownerID)
		if err != nil {
			return response{}, err
		}
		next.OwnerMembershipID = *ownerID
	}
	if version != order.Version {
		return response{}, stale.with()
	}
	if _, err := sc.lockActiveProject(ctx, order.ProjectID); err != nil {
		return response{}, err
	}
	if !openWorkOrder(order.State) {
		return response{}, lifecycle.with()
	}
	if next.OwnerMembershipID != order.OwnerMembershipID {
		if err := sc.lockWorkMemberships(ctx, &order.OwnerMembershipID, ownerID); err != nil {
			return response{}, err
		}
		if err := checkEligibility(owner, "own_work_orders"); err != nil {
			return response{}, err
		}
	}
	if reflect.DeepEqual(order, next) {
		return s.workOrderResponse(ctx, sc, row, http.StatusOK, "")
	}
	at := s.clock.now()
	if err := saveWorkOrder(ctx, sc.activity(at), order, next, "updated"); err != nil {
		return response{}, err
	}
	if next.OwnerMembershipID != order.OwnerMembershipID {
		batch := make(notificationBatch)
		batch.add("work_order_owner_changed", "work_order", next.ID, next, nil, &next.OwnerMembershipID)
		if err := s.enqueueNotifications(ctx, sc, at, batch); err != nil {
			return response{}, err
		}
	}
	return s.updatedWorkOrderResponse(ctx, sc, order.ID)
}

func (s *Server) transitionWorkOrder(r *http.Request, sc scope) (response, error) {
	row, err := sc.pathWorkOrder(r)
	if err != nil {
		return response{}, err
	}
	order := row.WorkOrder
	b, action, version, err := transitionBody(r, orderActions, func(action string) error {
		switch action {
		case "approve":
			return sc.require("approve_work_orders")
		case "sign_off", "refuse_sign_off":
			return sc.require("sign_off_work_orders")
		case "cancel":
			return sc.require("manage_work_orders")
		case "complete":
			if !sc.canManageOrder(order) {
				return forbidden.with()
			}
		}
		return nil
	})
	if err != nil {
		return response{}, err
	}
	var reason *string
	var taskIDs []int64
	if action == "cancel" || action == "refuse_sign_off" {
		reason = b.string("reason", true, multiline(500))
	}
	if action == "refuse_sign_off" {
		taskIDs = b.taskIDs()
	}
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	var selected []db.Task
	if action == "refuse_sign_off" {
		selected, err = sc.queries.GetVisibleTasksByID(ctx, db.GetVisibleTasksByIDParams{
			OrganisationID: sc.organisationID, TaskIds: taskIDs, AllWork: sc.seesAllWork(), ActorID: sc.actor.ID,
		})
		if err != nil {
			return response{}, err
		}
		if len(selected) != len(taskIDs) {
			return response{}, notFound.with()
		}
	}
	if version != order.Version {
		return response{}, stale.with()
	}
	project, err := sc.lockActiveProject(ctx, order.ProjectID)
	if err != nil {
		return response{}, err
	}
	activity := sc.activity(s.clock.now())
	next := order
	batch := make(notificationBatch)
	var activityAction string
	switch action {
	case "approve":
		if order.State != "draft" {
			return response{}, lifecycle.with()
		}
		rollup, err := sc.workOrderRollup(ctx, order.ID)
		if err != nil {
			return response{}, err
		}
		if rollup.Estimated == "0" {
			return response{}, lifecycle.with()
		}
		if err := sc.checkBudget(ctx, order.ProjectID, project.BudgetMinor, 0, &order.ID); err != nil {
			return response{}, err
		}
		next.State, activityAction = "approved", "approved"
		if !next.ApprovedAt.Valid {
			next.ApprovedAt = pgtype.Timestamptz{Time: activity.at, Valid: true}
		}
		batch.add("work_order_approved", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "complete":
		if order.State != "in_progress" {
			return response{}, lifecycle.with()
		}
		rollup, err := sc.workOrderRollup(ctx, order.ID)
		if err != nil {
			return response{}, err
		}
		if rollup.Done == 0 || rollup.Unfinished != 0 {
			return response{}, lifecycle.with()
		}
		next.State, activityAction = "completed", "completed"
		signatories, err := sc.queries.WorkOrderSignatories(ctx, sc.organisationID)
		if err != nil {
			return response{}, err
		}
		for _, memberID := range signatories {
			batch.add("work_order_completed", "work_order", order.ID, next, nil, &memberID)
		}
	case "sign_off":
		if order.State != "completed" {
			return response{}, lifecycle.with()
		}
		next.State, activityAction = "closed", "signed_off"
		next.ClosedAt = pgtype.Timestamptz{Time: activity.at, Valid: true}
		batch.add("work_order_signed_off", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "refuse_sign_off":
		if order.State != "completed" || slices.ContainsFunc(selected, func(task db.Task) bool {
			return task.WorkOrderID != order.ID || task.State != "done"
		}) {
			return response{}, lifecycle.with()
		}
		if err := sc.cascadeOrderTasks(ctx, activity, selected, "reopened", "in_progress", reason); err != nil {
			return response{}, err
		}
		next.State, next.LastReason, activityAction = "in_progress", reason, "refused_sign_off"
		for _, task := range selected {
			batch.add("task_reopened", "task", task.ID, next, &task, task.AssigneeMembershipID)
		}
		batch.add("work_order_sign_off_refused", "work_order", order.ID, next, nil, &order.OwnerMembershipID)
	case "cancel":
		if !openWorkOrder(order.State) {
			return response{}, lifecycle.with()
		}
		unfinished, err := sc.queries.ListUnfinishedTasks(ctx, db.ListUnfinishedTasksParams{
			OrganisationID: sc.organisationID, WorkOrderID: order.ID,
		})
		if err != nil {
			return response{}, err
		}
		if err := sc.cascadeOrderTasks(ctx, activity, unfinished, "cancelled", "cancelled", reason); err != nil {
			return response{}, err
		}
		next.State, next.LastReason, activityAction = "cancelled", reason, "cancelled"
		recipients := []*int64{&order.OwnerMembershipID}
		for _, task := range unfinished {
			recipients = append(recipients, task.AssigneeMembershipID)
		}
		batch.add("work_order_cancelled", "work_order", order.ID, next, nil, recipients...)
	}
	if err := saveWorkOrder(ctx, activity, order, next, activityAction); err != nil {
		return response{}, err
	}
	if err := s.enqueueNotifications(ctx, sc, activity.at, batch); err != nil {
		return response{}, err
	}
	return s.updatedWorkOrderResponse(ctx, sc, order.ID)
}

func (s scope) cascadeOrderTasks(ctx context.Context, activity activityWriter, tasks []db.Task, action, state string, reason *string) error {
	ids := make([]*int64, 0, len(tasks))
	for _, task := range tasks {
		ids = append(ids, task.AssigneeMembershipID)
	}
	if err := s.lockWorkMemberships(ctx, ids...); err != nil {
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

func (s *Server) updatedWorkOrderResponse(ctx context.Context, sc scope, id int64) (response, error) {
	row, err := sc.visibleWorkOrder(ctx, id)
	if isNotFound(err) {
		return response{status: http.StatusNoContent}, nil
	}
	if err != nil {
		return response{}, err
	}
	return s.workOrderResponse(ctx, sc, row, http.StatusOK, "")
}

func checkEligibility(member db.GetMembershipRow, permission string) error {
	if member.Membership.State != "active" || !slices.Contains(member.Permissions, permission) {
		return assignmentIneligible.with()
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

func recordWorkOrder(activity activityWriter, ctx context.Context, order db.WorkOrder, action string, before activityValues) error {
	return activity.recordWithAncestry(ctx, "work_order", order.ID, action, before, workOrderValues(order),
		&activityAncestry{"project", order.ProjectID, order.ID})
}

// The order lock protects task positions, the order version and cascades.
func (s scope) lockOrder(ctx context.Context, id int64) error {
	_, err := visible(s.queries.LockWorkOrder(ctx, db.LockWorkOrderParams{OrganisationID: s.organisationID, ID: id}))
	return err
}

func (s scope) lockTaskOrder(ctx context.Context, id int64) error {
	_, err := visible(s.queries.LockTaskWorkOrder(ctx, db.LockTaskWorkOrderParams{OrganisationID: s.organisationID, ID: id}))
	return err
}
