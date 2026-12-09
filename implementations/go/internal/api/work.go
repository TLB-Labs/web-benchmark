package api

import (
	"context"
	"errors"
	"net/http"

	"github.com/jackc/pgx/v5"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s *Server) registerWorkRoutes(mux *http.ServeMux, org string) {
	const customers = "/customers"
	const customer = customers + "/{customerId}"
	const projects = "/projects"
	const project = projects + "/{projectId}"
	const orders = "/work-orders"
	const order = orders + "/{workOrderId}"
	const tasks = order + "/tasks"
	const task = "/tasks/{taskId}"

	for _, route := range []struct {
		method, path string
		access       directoryAccess
		handle       func(*http.Request, scope) (response, error)
	}{
		{"GET", customers, readOnly, s.listCustomers},
		{"POST", customers, shareOrganisation, s.createCustomer},
		{"GET", customer, readOnly, s.getCustomer},
		{"PATCH", customer, shareOrganisation, s.updateCustomer},
		{"GET", projects, readOnly, s.listProjects},
		{"POST", projects, shareOrganisation, s.createProject},
		{"GET", project, readOnly, s.getProject},
		{"PATCH", project, shareOrganisation, s.updateProject},
		{"GET", orders, readOnly, s.listWorkOrders},
		{"POST", orders, shareOrganisation, s.createWorkOrder},
		{"GET", order, readOnly, s.getWorkOrder},
		{"PATCH", order, shareOrganisation, s.updateWorkOrder},
		{"POST", order + "/transitions", shareOrganisation, s.transitionWorkOrder},
		{"GET", tasks, readOnly, s.listTasks},
		{"POST", tasks, shareOrganisation, s.createTask},
		{"GET", task, readOnly, s.getTask},
		{"PATCH", task, shareOrganisation, s.updateTask},
		{"DELETE", task, shareOrganisation, s.deleteTask},
		{"POST", task + "/transitions", shareOrganisation, s.transitionTask},
	} {
		mux.HandleFunc(route.method+" "+org+route.path, s.serve(s.organisation(route.access, route.handle)))
	}
}

func (s scope) workLocation(collection string, id int64) string {
	return "/organisations/" + publicID(s.organisationID) + "/" + collection + "/" + publicID(id)
}

func (s scope) seesAllWork() bool { return s.has("see_all_work") }

func (s scope) canManageOrder(order db.WorkOrder) bool {
	return order.OwnerMembershipID == s.actor.ID || s.has("manage_work_orders")
}

func visible[T any](value T, err error) (T, error) {
	if errors.Is(err, pgx.ErrNoRows) {
		err = notFound.with()
	}
	return value, err
}

func (s scope) visibleCustomer(ctx context.Context, id int64) (db.Customer, error) {
	return visible(s.queries.GetVisibleCustomer(ctx, db.GetVisibleCustomerParams{
		OrganisationID: s.organisationID, ID: id, ActorID: s.actor.ID, AllWork: s.seesAllWork(),
	}))
}

func (s scope) visibleProject(ctx context.Context, id int64) (db.GetVisibleProjectRow, error) {
	return visible(s.queries.GetVisibleProject(ctx, db.GetVisibleProjectParams{
		OrganisationID: s.organisationID, ID: id, ActorID: s.actor.ID, AllWork: s.seesAllWork(),
	}))
}

func (s scope) visibleWorkOrder(ctx context.Context, id int64) (db.GetVisibleWorkOrderRow, error) {
	return visible(s.queries.GetVisibleWorkOrder(ctx, db.GetVisibleWorkOrderParams{
		OrganisationID: s.organisationID, ID: id, ActorID: s.actor.ID, AllWork: s.seesAllWork(),
	}))
}

func (s scope) lockActiveProject(ctx context.Context, id int64) (db.LockProjectRow, error) {
	project, err := s.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: s.organisationID, ID: id})
	if err != nil {
		return project, err
	}
	if project.ProjectState != "active" || project.CustomerState != "active" {
		return project, lifecycle.with()
	}
	return project, nil
}

func (s scope) checkBudget(ctx context.Context, projectID, budget, delta int64, approvingID *int64) error {
	exceeded, err := s.queries.ProjectBudgetExceeded(ctx, db.ProjectBudgetExceededParams{
		OrganisationID: s.organisationID, ProjectID: projectID, BudgetMinor: budget, ValueDelta: delta, ApprovingID: approvingID,
	})
	if err == nil && exceeded {
		return budgetExceeded.with()
	}
	return err
}

func (s scope) workMembership(ctx context.Context, id int64) (db.GetMembershipRow, error) {
	return visible(s.queries.GetMembership(ctx, db.GetMembershipParams{OrganisationID: s.organisationID, ID: id}))
}

func (s scope) lockWorkMemberships(ctx context.Context, ids ...*int64) error {
	membershipIDs := make([]int64, 0, len(ids))
	for _, id := range ids {
		if id != nil {
			membershipIDs = append(membershipIDs, *id)
		}
	}
	if len(membershipIDs) == 0 {
		return nil
	}
	// PostgreSQL orders the set numerically and takes each lock once.
	_, err := s.queries.LockWorkMemberships(ctx, db.LockWorkMembershipsParams{
		OrganisationID: s.organisationID, MembershipIds: membershipIDs,
	})
	return err
}

func workBody(r *http.Request) (*body, error) {
	if _, err := query(r, nil); err != nil {
		return nil, err
	}
	return readBody(r)
}

func openWorkOrder(state string) bool {
	return state == "draft" || state == "approved" || state == "in_progress"
}

func isNotFound(err error) bool {
	var p *problem
	return errors.As(err, &p) && p.Status == http.StatusNotFound
}
