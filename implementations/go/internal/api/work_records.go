package api

import (
	"net/http"
	"reflect"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s *Server) listCustomers(r *http.Request, sc scope) (response, error) {
	allowed := pagingFields()
	allowed["state"], allowed["q"] = queryEnum("active", "archived", "all"), searchCheck
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	paging := pageParameters(values)
	if paging.state == "" {
		paging.state = "active"
	}
	ctx := r.Context()
	filters := db.CountCustomersParams{
		OrganisationID: sc.organisationID, ActorID: sc.actor.ID, AllWork: sc.seesAllWork(),
		StateFilter: paging.state, Search: likeSearch(values["q"]),
	}
	total, err := sc.queries.CountCustomers(ctx, filters)
	if err != nil {
		return response{}, err
	}
	rows, err := sc.queries.ListCustomers(ctx, db.ListCustomersParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		StateFilter: filters.StateFilter, Search: filters.Search, PageLimit: paging.limit, PageOffset: paging.offset,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]customerSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, summarizeCustomer(row.Customer))
	}
	return response{status: http.StatusOK, body: page[customerSummary]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) getCustomer(r *http.Request, sc scope) (response, error) {
	id, err := pathID(r, "customerId")
	if err != nil {
		return response{}, err
	}
	customer, err := sc.visibleCustomer(r.Context(), id)
	if err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: representCustomer(customer)}, nil
}

func customerFields(b *body, customer *db.Customer, create bool) {
	assign(&customer.Name, b.string("name", create, name(160)))
	customer.ContactName = b.nullableString("contactName", name(120), customer.ContactName)
	customer.Email = b.nullableString("email", email, customer.Email)
	customer.Phone = b.nullableString("phone", phone, customer.Phone)
	customer.PostalAddress = b.nullableString("postalAddress", multiline(500), customer.PostalAddress)
	customer.Notes = b.nullableString("notes", multiline(4000), customer.Notes)
}

func (s *Server) createCustomer(r *http.Request, sc scope) (response, error) {
	if err := sc.require("manage_customers"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	var input db.Customer
	customerFields(b, &input, true)
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx, at := r.Context(), s.clock.now()
	customer, err := sc.queries.CreateCustomer(ctx, db.CreateCustomerParams{
		OrganisationID: sc.organisationID, Name: input.Name, ContactName: input.ContactName, Email: input.Email,
		Phone: input.Phone, PostalAddress: input.PostalAddress, Notes: input.Notes, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "customer", customer.ID, "created", nil, customerValues(customer)); err != nil {
		return response{}, err
	}
	if !sc.seesAllWork() {
		return response{status: http.StatusCreated}, nil
	}
	return response{status: http.StatusCreated, body: representCustomer(customer), location: sc.workLocation("customers", customer.ID)}, nil
}

func (s *Server) updateCustomer(r *http.Request, sc scope) (response, error) {
	id, err := pathID(r, "customerId")
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	if _, err := visible(sc.queries.LockCustomer(ctx, db.LockCustomerParams{OrganisationID: sc.organisationID, ID: id})); err != nil {
		return response{}, err
	}
	customer, err := sc.visibleCustomer(ctx, id)
	if err != nil {
		return response{}, err
	}
	if err := sc.require("manage_customers"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	version := b.version()
	state := b.string("state", false, enum(archiveStates...))
	hasEdits := len(b.values) > 0
	next := customer
	assign(&next.State, state)
	customerFields(b, &next, false)
	if err := checkArchivePatch(b, state, hasEdits); err != nil {
		return response{}, err
	}
	if version != customer.Version {
		return response{}, stale.with()
	}
	if state != nil && *state == customer.State {
		return response{status: http.StatusOK, body: representCustomer(customer)}, nil
	}
	if customer.State == "archived" && state == nil {
		return response{}, lifecycle.with()
	}
	if next.State == "archived" {
		blocked, err := sc.queries.CustomerHasActiveProjects(ctx, db.CustomerHasActiveProjectsParams{
			OrganisationID: sc.organisationID, CustomerID: id,
		})
		if err != nil {
			return response{}, err
		}
		if blocked {
			return response{}, lifecycle.with()
		}
	}
	if reflect.DeepEqual(customer, next) {
		return response{status: http.StatusOK, body: representCustomer(customer)}, nil
	}
	at := s.clock.now()
	updated, err := sc.queries.UpdateCustomer(ctx, db.UpdateCustomerParams{
		OrganisationID: sc.organisationID, ID: id, Name: next.Name, ContactName: next.ContactName, Email: next.Email,
		Phone: next.Phone, PostalAddress: next.PostalAddress, Notes: next.Notes, State: next.State, UpdatedAt: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "customer", id, archiveAction(state), customerValues(customer), customerValues(updated)); err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: representCustomer(updated)}, nil
}

func (s *Server) listProjects(r *http.Request, sc scope) (response, error) {
	allowed := pagingFields()
	allowed["state"], allowed["customerId"] = queryEnum("active", "archived", "all"), queryID
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	paging := pageParameters(values)
	if paging.state == "" {
		paging.state = "active"
	}
	ctx := r.Context()
	filters := db.CountProjectsParams{
		OrganisationID: sc.organisationID, ActorID: sc.actor.ID, AllWork: sc.seesAllWork(),
		StateFilter: paging.state, CustomerFilter: optionalID(values["customerId"]),
	}
	total, err := sc.queries.CountProjects(ctx, filters)
	if err != nil {
		return response{}, err
	}
	rows, err := sc.queries.ListProjects(ctx, db.ListProjectsParams{
		OrganisationID: filters.OrganisationID, ActorID: filters.ActorID, AllWork: filters.AllWork,
		StateFilter: filters.StateFilter, CustomerFilter: filters.CustomerFilter, PageLimit: paging.limit, PageOffset: paging.offset,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]projectSummary, 0, len(rows))
	for _, row := range rows {
		items = append(items, summarizeProject(row.Project, row.CustomerName))
	}
	return response{status: http.StatusOK, body: page[projectSummary]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) getProject(r *http.Request, sc scope) (response, error) {
	id, err := pathID(r, "projectId")
	if err != nil {
		return response{}, err
	}
	project, err := sc.visibleProject(r.Context(), id)
	if err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	return sc.projectResponse(r.Context(), project, http.StatusOK, "")
}

func projectFields(b *body, project *db.Project, create bool) {
	assign(&project.Name, b.string("name", create, name(160)))
	assign(&project.BudgetMinor, b.amount("budgetMinor", create, maxBudget))
	project.Description = b.nullableString("description", multiline(4000), project.Description)
}

func (s *Server) createProject(r *http.Request, sc scope) (response, error) {
	if err := sc.require("manage_projects"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	var input db.Project
	assign(&input.CustomerID, b.id("customerId", true))
	projectFields(b, &input, true)
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	if _, err := visible(sc.queries.ShareCustomer(ctx, db.ShareCustomerParams{OrganisationID: sc.organisationID, ID: input.CustomerID})); err != nil {
		return response{}, err
	}
	customer, err := sc.visibleCustomer(ctx, input.CustomerID)
	if err != nil {
		return response{}, err
	}
	if customer.State != "active" {
		return response{}, lifecycle.with()
	}
	at := s.clock.now()
	project, err := sc.queries.CreateProject(ctx, db.CreateProjectParams{
		OrganisationID: sc.organisationID, CustomerID: customer.ID, Name: input.Name,
		Description: input.Description, BudgetMinor: input.BudgetMinor, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "project", project.ID, "created", nil, projectValues(project)); err != nil {
		return response{}, err
	}
	if !sc.seesAllWork() {
		return response{status: http.StatusCreated}, nil
	}
	return sc.projectResponse(ctx, db.GetVisibleProjectRow{
		Project: project, CustomerName: customer.Name, CustomerState: customer.State,
	}, http.StatusCreated, sc.workLocation("projects", project.ID))
}

func (s *Server) updateProject(r *http.Request, sc scope) (response, error) {
	id, err := pathID(r, "projectId")
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	if _, err := visible(sc.queries.ShareProjectCustomer(ctx, db.ShareProjectCustomerParams{OrganisationID: sc.organisationID, ID: id})); err != nil {
		return response{}, err
	}
	locked, err := sc.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: sc.organisationID, ID: id})
	if err != nil {
		return response{}, err
	}
	row, err := sc.visibleProject(ctx, id)
	if err != nil {
		return response{}, err
	}
	if err := sc.require("manage_projects"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	version := b.version()
	state := b.string("state", false, enum(archiveStates...))
	hasEdits := len(b.values) > 0
	project := row.Project
	next := project
	assign(&next.State, state)
	projectFields(b, &next, false)
	if err := checkArchivePatch(b, state, hasEdits); err != nil {
		return response{}, err
	}
	if version != project.Version {
		return response{}, stale.with()
	}
	if state != nil && *state == project.State {
		return sc.projectResponse(ctx, row, http.StatusOK, "")
	}
	if locked.CustomerState == "archived" || (locked.ProjectState == "archived" && state == nil) {
		return response{}, lifecycle.with()
	}
	if next.State == "archived" {
		blocked, err := sc.queries.ProjectHasUnfinishedWork(ctx, db.ProjectHasUnfinishedWorkParams{
			OrganisationID: sc.organisationID, ProjectID: id,
		})
		if err != nil {
			return response{}, err
		}
		if blocked {
			return response{}, lifecycle.with()
		}
	}
	if next.BudgetMinor < locked.BudgetMinor {
		if err := sc.checkBudget(ctx, id, next.BudgetMinor, 0, nil); err != nil {
			return response{}, err
		}
	}
	if reflect.DeepEqual(project, next) {
		return sc.projectResponse(ctx, row, http.StatusOK, "")
	}
	at := s.clock.now()
	updated, err := sc.queries.UpdateProject(ctx, db.UpdateProjectParams{
		OrganisationID: sc.organisationID, ID: id, Name: next.Name, Description: next.Description,
		BudgetMinor: next.BudgetMinor, State: next.State, UpdatedAt: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "project", id, archiveAction(state), projectValues(project), projectValues(updated)); err != nil {
		return response{}, err
	}
	row.Project = updated
	return sc.projectResponse(ctx, row, http.StatusOK, "")
}

func checkArchivePatch(b *body, state *string, hasEdits bool) error {
	if err := b.finish(); err != nil {
		return err
	}
	if (state != nil) == hasEdits {
		return invalidCombination()
	}
	return nil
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
