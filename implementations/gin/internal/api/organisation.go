package api

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (s *server) getOrganisation(c *gin.Context, org *organisationScope) (result, error) {
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	row, err := org.queries.OrganisationByID(c.Request.Context(), org.id)
	return ok(organisationView(row)), visibleRecord(err)
}

func (s *server) updateOrganisation(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("update_organisation"); err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var version int32
	var newName, newZone *string
	if err := bindJSON(c, func(body *object) {
		version = body.version()
		newName = body.text("name", false, name)
		newZone = body.text("timeZone", false, s.timeZone)
		body.requireChange(newName != nil || newZone != nil)
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	before, err := org.queries.OrganisationByID(ctx, org.id)
	if err != nil {
		return result{}, err
	}
	if before.Version != version {
		return result{}, stale.error()
	}
	change := db.EditOrganisationParams{ID: org.id, Name: before.Name, TimeZone: before.TimeZone}
	if newName != nil {
		change.Name = *newName
	}
	if newZone != nil {
		change.TimeZone = *newZone
	}
	if change.Name == before.Name && change.TimeZone == before.TimeZone {
		return ok(organisationView(before)), nil
	}

	change.UpdatedAt = commandTime()
	after, err := org.queries.EditOrganisation(ctx, change)
	if err != nil {
		return result{}, err
	}
	err = org.activity(change.UpdatedAt).record(ctx, "organisation", org.id, "updated", organisationValues(before), organisationValues(after))
	return ok(organisationView(after)), err
}

var permissionCatalogue = []string{
	"update_organisation", "manage_memberships", "manage_roles", "manage_customers",
	"manage_projects", "see_all_work", "manage_work_orders", "approve_work_orders",
	"sign_off_work_orders", "own_work_orders", "be_assigned_tasks", "contribute", "see_activity_log", "see_reports",
}

var startingRoles = []struct {
	name   string
	admin  bool
	grants []string
}{
	{name: "Administrator", admin: true, grants: permissionCatalogue},
	{name: "Manager", grants: permissionCatalogue[3:]},
	{name: "Technician", grants: []string{"be_assigned_tasks", "contribute"}},
	{name: "Viewer", grants: []string{"see_all_work", "see_reports"}},
}

func foundOrganisation(ctx context.Context, q *db.Queries, settings db.InsertOrganisationParams, user db.InsertUserRow) error {
	org, err := q.InsertOrganisation(ctx, settings)
	if err != nil {
		return err
	}
	at := settings.At
	if err := q.InitialiseWorkOrderCounter(ctx, db.InitialiseWorkOrderCounterParams{OrganisationID: org.ID, At: at}); err != nil {
		return err
	}

	var adminID int64
	roles := make([]db.Role, 0, len(startingRoles))
	for _, starter := range startingRoles {
		role, err := createRoleWithGrants(ctx, q, db.InsertRoleParams{
			OrganisationID: org.ID, Name: starter.name, IsAdministrator: starter.admin, At: at,
		}, starter.grants)
		if err != nil {
			return err
		}
		roles = append(roles, role)
		if starter.admin {
			adminID = role.ID
		}
	}
	founder, err := createMembershipWithRole(ctx, q, db.InsertMembershipParams{
		OrganisationID: org.ID, UserID: &user.ID, RoleID: adminID, State: "active", At: at,
	})
	if err != nil {
		return err
	}
	activity := activityWriter{q, org.ID, founder.ID, at}
	if err := activity.record(ctx, "organisation", org.ID, "created", nil, organisationValues(org)); err != nil {
		return err
	}
	for i, role := range roles {
		if err := activity.record(ctx, "role", role.ID, "created", nil, roleValues(role, startingRoles[i].grants)); err != nil {
			return err
		}
	}
	return activity.record(ctx, "membership", founder.ID, "created", nil, membershipValues(founder, &user.Name, user.Email))
}
