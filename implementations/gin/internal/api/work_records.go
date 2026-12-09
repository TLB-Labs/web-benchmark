package api

import (
	"net/http"
	"reflect"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (s *server) listCustomers(c *gin.Context, org *organisationScope) (result, error) {
	allowed := paginationRules()
	allowed["state"], allowed["q"] = queryEnum("active", "archived", "all"), searchCheck
	query, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	paging := readPagination(query)
	state := query.Get("state")
	if state == "" {
		state = "active"
	}
	ctx := c.Request.Context()
	filters := db.CountCustomersParams{
		OrganisationID: org.id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
		StateFilter: state, Search: likeSearch(query.Get("q")),
	}
	total, err := org.queries.CountCustomers(ctx, filters)
	if err != nil {
		return result{}, err
	}
	rows, err := org.queries.ListCustomers(ctx, db.ListCustomersParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		StateFilter: filters.StateFilter, Search: filters.Search, PageLimit: paging.Limit, PageOffset: paging.Offset,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]customerSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, summarizeCustomer(row.Customer))
	}
	return ok(page[customerSummary]{pagination: paging, Items: items, Total: total}), nil
}

func (s *server) getCustomer(c *gin.Context, org *organisationScope) (result, error) {
	id, err := pathID(c, "customerId")
	if err != nil {
		return result{}, err
	}
	customer, err := org.visibleCustomer(c.Request.Context(), id)
	if err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	return ok(representCustomer(customer)), nil
}

func customerFields(b *object, customer *db.Customer, create bool) {
	assign(&customer.Name, b.text("name", create, workName))
	customer.ContactName = b.nullableString("contactName", name, customer.ContactName)
	customer.Email = b.nullableString("email", email, customer.Email)
	customer.Phone = b.nullableString("phone", phone, customer.Phone)
	customer.PostalAddress = b.nullableString("postalAddress", multiline(500), customer.PostalAddress)
	customer.Notes = b.nullableString("notes", multiline(4000), customer.Notes)
}

func (s *server) createCustomer(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("manage_customers"); err != nil {
		return result{}, err
	}
	var input db.Customer
	if err := bindWorkJSON(c, func(body *object) {
		customerFields(body, &input, true)
	}); err != nil {
		return result{}, err
	}
	ctx, at := c.Request.Context(), commandTime()
	customer, err := org.queries.CreateCustomer(ctx, db.CreateCustomerParams{
		OrganisationID: org.id, Name: input.Name, ContactName: input.ContactName, Email: input.Email,
		Phone: input.Phone, PostalAddress: input.PostalAddress, Notes: input.Notes, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := org.activity(at).record(ctx, "customer", customer.ID, "created", nil, customerValues(customer)); err != nil {
		return result{}, err
	}
	if !org.seesAllWork() {
		return result{status: http.StatusCreated}, nil
	}
	return createdIn(org.id, "customers", customer.ID, representCustomer(customer)), nil
}

func (s *server) updateCustomer(c *gin.Context, org *organisationScope) (result, error) {
	id, err := pathID(c, "customerId")
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	if _, err := org.queries.LockCustomer(ctx, db.LockCustomerParams{OrganisationID: org.id, ID: id}); err != nil {
		return result{}, visibleRecord(err)
	}
	customer, err := org.visibleCustomer(ctx, id)
	if err != nil {
		return result{}, err
	}
	if err := org.require("manage_customers"); err != nil {
		return result{}, err
	}
	next := customer
	var version int32
	var state *string
	if err := bindWorkJSON(c, func(body *object) {
		version = body.version()
		hasState := body.has("state")
		state = body.text("state", false, oneOf(archiveStates...))
		hasEdits := len(body.fields) > 0
		assign(&next.State, state)
		customerFields(body, &next, false)
		body.requireCombination(hasState != hasEdits)
	}); err != nil {
		return result{}, err
	}
	if version != customer.Version {
		return result{}, stale.error()
	}
	if state != nil && *state == customer.State {
		return ok(representCustomer(customer)), nil
	}
	if customer.State == "archived" && state == nil {
		return result{}, lifecycle.error()
	}
	if next.State == "archived" {
		blocked, err := org.queries.CustomerHasActiveProjects(ctx, db.CustomerHasActiveProjectsParams{
			OrganisationID: org.id, CustomerID: id,
		})
		if err != nil {
			return result{}, err
		}
		if blocked {
			return result{}, lifecycle.error()
		}
	}
	if reflect.DeepEqual(customer, next) {
		return ok(representCustomer(customer)), nil
	}
	at := commandTime()
	updated, err := org.queries.UpdateCustomer(ctx, db.UpdateCustomerParams{
		OrganisationID: org.id, ID: id, Name: next.Name, ContactName: next.ContactName, Email: next.Email,
		Phone: next.Phone, PostalAddress: next.PostalAddress, Notes: next.Notes, State: next.State, UpdatedAt: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := org.activity(at).record(ctx, "customer", id, archiveAction(state), customerValues(customer), customerValues(updated)); err != nil {
		return result{}, err
	}
	return ok(representCustomer(updated)), nil
}

func (s *server) listProjects(c *gin.Context, org *organisationScope) (result, error) {
	allowed := paginationRules()
	allowed["state"], allowed["customerId"] = queryEnum("active", "archived", "all"), queryID
	query, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	paging := readPagination(query)
	state := query.Get("state")
	if state == "" {
		state = "active"
	}
	ctx := c.Request.Context()
	filters := db.CountProjectsParams{
		OrganisationID: org.id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
		StateFilter: state, CustomerFilter: optionalID(query.Get("customerId")),
	}
	total, err := org.queries.CountProjects(ctx, filters)
	if err != nil {
		return result{}, err
	}
	rows, err := org.queries.ListProjects(ctx, db.ListProjectsParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		StateFilter: filters.StateFilter, CustomerFilter: filters.CustomerFilter, PageLimit: paging.Limit, PageOffset: paging.Offset,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]projectSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, summarizeProject(row.Project, row.CustomerName))
	}
	return ok(page[projectSummary]{pagination: paging, Items: items, Total: total}), nil
}

func (s *server) getProject(c *gin.Context, org *organisationScope) (result, error) {
	id, err := pathID(c, "projectId")
	if err != nil {
		return result{}, err
	}
	project, err := org.visibleProject(c.Request.Context(), id)
	if err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	return org.projectResponse(c.Request.Context(), project, http.StatusOK, "")
}

func projectFields(b *object, project *db.Project, create bool) {
	assign(&project.Name, b.text("name", create, workName))
	assign(&project.BudgetMinor, b.amount("budgetMinor", create, maxBudget))
	project.Description = b.nullableString("description", multiline(4000), project.Description)
}

func (s *server) createProject(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("manage_projects"); err != nil {
		return result{}, err
	}
	var input db.Project
	if err := bindWorkJSON(c, func(body *object) {
		assign(&input.CustomerID, body.id("customerId", true))
		projectFields(body, &input, true)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	if _, err := org.queries.ShareCustomer(ctx, db.ShareCustomerParams{OrganisationID: org.id, ID: input.CustomerID}); err != nil {
		return result{}, visibleRecord(err)
	}
	customer, err := org.visibleCustomer(ctx, input.CustomerID)
	if err != nil {
		return result{}, err
	}
	if customer.State != "active" {
		return result{}, lifecycle.error()
	}
	at := commandTime()
	project, err := org.queries.CreateProject(ctx, db.CreateProjectParams{
		OrganisationID: org.id, CustomerID: customer.ID, Name: input.Name,
		Description: input.Description, BudgetMinor: input.BudgetMinor, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := org.activity(at).record(ctx, "project", project.ID, "created", nil, projectValues(project)); err != nil {
		return result{}, err
	}
	if !org.seesAllWork() {
		return result{status: http.StatusCreated}, nil
	}
	return org.projectResponse(ctx, db.GetVisibleProjectRow{
		Project: project, CustomerName: customer.Name, CustomerState: customer.State,
	}, http.StatusCreated, org.workLocation("projects", project.ID))
}

func (s *server) updateProject(c *gin.Context, org *organisationScope) (result, error) {
	id, err := pathID(c, "projectId")
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	if _, err := org.queries.ShareProjectCustomer(ctx, db.ShareProjectCustomerParams{OrganisationID: org.id, ID: id}); err != nil {
		return result{}, visibleRecord(err)
	}
	locked, err := org.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: org.id, ID: id})
	if err != nil {
		return result{}, err
	}
	row, err := org.visibleProject(ctx, id)
	if err != nil {
		return result{}, err
	}
	if err := org.require("manage_projects"); err != nil {
		return result{}, err
	}
	project := row.Project
	next := project
	var version int32
	var state *string
	if err := bindWorkJSON(c, func(body *object) {
		version = body.version()
		hasState := body.has("state")
		state = body.text("state", false, oneOf(archiveStates...))
		hasEdits := len(body.fields) > 0
		assign(&next.State, state)
		projectFields(body, &next, false)
		body.requireCombination(hasState != hasEdits)
	}); err != nil {
		return result{}, err
	}
	if version != project.Version {
		return result{}, stale.error()
	}
	if state != nil && *state == project.State {
		return org.projectResponse(ctx, row, http.StatusOK, "")
	}
	if locked.CustomerState == "archived" || (locked.ProjectState == "archived" && state == nil) {
		return result{}, lifecycle.error()
	}
	if next.State == "archived" {
		blocked, err := org.queries.ProjectHasUnfinishedWork(ctx, db.ProjectHasUnfinishedWorkParams{
			OrganisationID: org.id, ProjectID: id,
		})
		if err != nil {
			return result{}, err
		}
		if blocked {
			return result{}, lifecycle.error()
		}
	}
	if next.BudgetMinor < locked.BudgetMinor {
		if err := org.checkBudget(ctx, id, next.BudgetMinor, 0, nil); err != nil {
			return result{}, err
		}
	}
	if reflect.DeepEqual(project, next) {
		return org.projectResponse(ctx, row, http.StatusOK, "")
	}
	at := commandTime()
	updated, err := org.queries.UpdateProject(ctx, db.UpdateProjectParams{
		OrganisationID: org.id, ID: id, Name: next.Name, Description: next.Description,
		BudgetMinor: next.BudgetMinor, State: next.State, UpdatedAt: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := org.activity(at).record(ctx, "project", id, archiveAction(state), projectValues(project), projectValues(updated)); err != nil {
		return result{}, err
	}
	row.Project = updated
	return org.projectResponse(ctx, row, http.StatusOK, "")
}

func archiveAction(state *string) string {
	switch {
	case state == nil:
		return "updated"
	case *state == "archived":
		return "archived"
	default:
		return "restored"
	}
}
