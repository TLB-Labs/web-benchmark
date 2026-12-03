package api

import (
	"context"
	"errors"
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

func (org *organisationScope) workLocation(collection string, id int64) string {
	return "/organisations/" + decimalID(org.id) + "/" + collection + "/" + decimalID(id)
}

func (org *organisationScope) seesAllWork() bool { return org.has("see_all_work") }

func (org *organisationScope) canManageOrder(order db.WorkOrder) bool {
	return order.OwnerMembershipID == org.actor.ID || org.has("manage_work_orders")
}

func visible[T any](value T, err error) (T, error) {
	return value, visibleRecord(err)
}

func (org *organisationScope) visibleCustomer(ctx context.Context, id int64) (db.Customer, error) {
	return visible(org.queries.GetVisibleCustomer(ctx, db.GetVisibleCustomerParams{
		OrganisationID: org.id, ID: id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
	}))
}

func (org *organisationScope) visibleProject(ctx context.Context, id int64) (db.GetVisibleProjectRow, error) {
	return visible(org.queries.GetVisibleProject(ctx, db.GetVisibleProjectParams{
		OrganisationID: org.id, ID: id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
	}))
}

func (org *organisationScope) visibleWorkOrder(ctx context.Context, id int64) (db.GetVisibleWorkOrderRow, error) {
	return visible(org.queries.GetVisibleWorkOrder(ctx, db.GetVisibleWorkOrderParams{
		OrganisationID: org.id, ID: id, ActorID: org.actor.ID, AllWork: org.seesAllWork(),
	}))
}

func (org *organisationScope) lockActiveProject(ctx context.Context, id int64) (db.LockProjectRow, error) {
	project, err := org.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: org.id, ID: id})
	if err != nil {
		return project, err
	}
	if project.ProjectState != "active" || project.CustomerState != "active" {
		return project, lifecycle.error()
	}
	return project, nil
}

func (org *organisationScope) checkBudget(ctx context.Context, projectID, budget, delta int64, approvingID *int64) error {
	exceeded, err := org.queries.ProjectBudgetExceeded(ctx, db.ProjectBudgetExceededParams{
		OrganisationID: org.id, ProjectID: projectID, BudgetMinor: budget, ValueDelta: delta, ApprovingID: approvingID,
	})
	if err == nil && exceeded {
		return budgetExceeded.error()
	}
	return err
}

func (org *organisationScope) workMembership(ctx context.Context, id int64) (db.MembershipByIDRow, error) {
	return visible(org.queries.MembershipByID(ctx, db.MembershipByIDParams{OrganisationID: org.id, ID: id}))
}

func (org *organisationScope) lockWorkMemberships(ctx context.Context, ids ...*int64) error {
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
	_, err := org.queries.LockWorkMemberships(ctx, db.LockWorkMembershipsParams{
		OrganisationID: org.id, MembershipIds: membershipIDs,
	})
	return err
}

func openWorkOrder(state string) bool {
	return state == "draft" || state == "approved" || state == "in_progress"
}

func isNotFound(err error) bool {
	var p *problem
	return errors.As(err, &p) && p.Status == http.StatusNotFound
}
