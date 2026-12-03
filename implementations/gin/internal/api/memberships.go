package api

import (
	"context"
	"errors"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
)

func (s *server) listMemberships(c *gin.Context, org *organisationScope) (result, error) {
	paging, state, err := pageQuery(c, true)
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	rows, err := org.queries.ListOrganisationMemberships(ctx, db.ListOrganisationMembershipsParams{
		OrganisationID: org.id, StateFilter: state, PageLimit: paging.Limit, PageOffset: paging.Offset,
	})
	if err != nil {
		return result{}, err
	}
	total, err := org.queries.OrganisationMembershipCount(ctx, db.OrganisationMembershipCountParams{
		OrganisationID: org.id, StateFilter: state,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]membershipResource, 0, len(rows))
	includeEmail := org.has("manage_memberships")
	for _, row := range rows {
		var address *string
		if includeEmail {
			address = &row.Email
		}
		items = append(items, membershipView(row.Membership, row.RoleName, row.UserName, address))
	}
	return ok(page[membershipResource]{paging, items, total}), nil
}

func (s *server) createMembership(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("manage_memberships"); err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var address *string
	var roleID *int64
	if err := bindJSON(c, func(body *object) {
		address = body.text("email", true, email)
		roleID = body.id("roleId", true)
	}); err != nil {
		return result{}, err
	}

	ctx, q := c.Request.Context(), org.queries
	// Registration and invitations take these locks in the same order.
	if err := q.LockInvitationAddress(ctx, *address); err != nil {
		return result{}, err
	}
	if err := org.lock(ctx); err != nil {
		return result{}, err
	}
	if err := org.require("manage_memberships"); err != nil {
		return result{}, err
	}
	role, err := q.RoleByID(ctx, db.RoleByIDParams{OrganisationID: org.id, ID: *roleID})
	if err != nil {
		return result{}, visibleRecord(err)
	}
	if err := org.mayDelegate(role.Grants); err != nil {
		return result{}, err
	}

	input := db.InsertMembershipParams{OrganisationID: org.id, RoleID: *roleID, InvitedEmail: address, State: "invited"}
	var name *string
	user, err := q.UserByEmail(ctx, *address)
	switch {
	case err == nil:
		input.UserID, input.InvitedEmail, input.State = &user.ID, nil, "active"
		name = &user.Name
	case !errors.Is(err, pgx.ErrNoRows):
		return result{}, err
	}
	exists, err := q.HasMembershipForAddress(ctx, db.HasMembershipForAddressParams{
		OrganisationID: org.id, UserID: input.UserID, Address: address,
	})
	if err != nil {
		return result{}, err
	}
	if exists {
		return result{}, duplicateMembership.error()
	}
	input.At = commandTime()
	row, err := createMembershipWithRole(ctx, q, input)
	if err != nil {
		return result{}, err
	}
	err = org.activity(input.At).record(ctx, "membership", row.ID, "created", nil, membershipValues(row, name, *address))
	return createdIn(org.id, "memberships", row.ID, membershipView(row, role.Role.Name, name, address)), err
}

func createMembershipWithRole(ctx context.Context, q *db.Queries, input db.InsertMembershipParams) (db.Membership, error) {
	row, err := q.InsertMembership(ctx, input)
	if err != nil {
		return db.Membership{}, uniqueViolation(err, duplicateMembership, "memberships_user_id_organisation_id_key", "memberships_pending_email_key")
	}
	return row, q.RecordRoleUse(ctx, db.RecordRoleUseParams{OrganisationID: row.OrganisationID, ID: row.RoleID})
}

func (s *server) updateMembership(c *gin.Context, org *organisationScope) (result, error) {
	id, err := pathID(c, "membershipId")
	if err != nil {
		return result{}, err
	}
	ctx, q := c.Request.Context(), org.queries
	// Work assignment commands share the membership row lock before checking
	// eligibility. Organisation-level serialisation guards directory changes.
	if _, err := q.LockMembership(ctx, db.LockMembershipParams{OrganisationID: org.id, ID: id}); err != nil {
		return result{}, visibleRecord(err)
	}
	current, err := q.MembershipByID(ctx, db.MembershipByIDParams{OrganisationID: org.id, ID: id})
	if err != nil {
		return result{}, visibleRecord(err)
	}
	if err := org.require("manage_memberships"); err != nil {
		return result{}, err
	}
	if err := org.mayDelegate(current.Grants); err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var version int32
	var nextRoleID *int64
	var nextState *string
	if err := bindJSON(c, func(body *object) {
		version = body.version()
		nextRoleID = body.id("roleId", false)
		nextState = body.text("state", false, oneOf("active", "suspended"))
		body.requireChange(nextRoleID != nil || nextState != nil)
	}); err != nil {
		return result{}, err
	}

	row := current.Membership
	change := db.EditMembershipParams{OrganisationID: org.id, ID: row.ID, RoleID: row.RoleID, State: row.State}
	roleName, isAdministrator := current.RoleName, current.IsAdministrator
	if nextRoleID != nil && *nextRoleID != row.RoleID {
		proposed, err := q.RoleByID(ctx, db.RoleByIDParams{OrganisationID: org.id, ID: *nextRoleID})
		if err != nil {
			return result{}, visibleRecord(err)
		}
		if err := org.mayDelegate(proposed.Grants); err != nil {
			return result{}, err
		}
		change.RoleID, roleName, isAdministrator = proposed.Role.ID, proposed.Role.Name, proposed.Role.IsAdministrator
	}
	if row.Version != version {
		return result{}, stale.error()
	}
	if nextState != nil {
		if row.State == "invited" {
			return result{}, lifecycle.error()
		}
		change.State = *nextState
	}
	if row.RoleID == change.RoleID && row.State == change.State {
		return ok(membershipView(row, roleName, current.UserName, &current.Email)), nil
	}
	action, err := org.checkMembershipChange(ctx, row, change.State, current.IsAdministrator, isAdministrator)
	if err != nil {
		return result{}, err
	}

	change.UpdatedAt = commandTime()
	after, err := q.EditMembership(ctx, change)
	if err != nil {
		return result{}, err
	}
	if row.RoleID != after.RoleID {
		if err := q.RecordRoleUse(ctx, db.RecordRoleUseParams{OrganisationID: org.id, ID: after.RoleID}); err != nil {
			return result{}, err
		}
	}
	if err := org.activity(change.UpdatedAt).record(ctx, "membership", row.ID, action,
		membershipValues(row, current.UserName, current.Email), membershipValues(after, current.UserName, current.Email)); err != nil {
		return result{}, err
	}

	if row.ID == org.actor.ID {
		// Read the actor after their own membership changes to enforce the
		// response's visibility and email projection in the command state.
		if err := org.loadActor(ctx); errors.Is(err, pgx.ErrNoRows) {
			return result{status: 204}, nil
		} else if err != nil {
			return result{}, err
		}
	}
	var email *string
	if org.has("manage_memberships") {
		email = &current.Email
	}
	return ok(membershipView(after, roleName, current.UserName, email)), nil
}

func (o *organisationScope) checkMembershipChange(ctx context.Context, member db.Membership, state string, wasAdmin, isAdmin bool) (string, error) {
	action := "updated"
	if member.State == "active" && state == "suspended" {
		busy, err := o.queries.HasOpenAssignments(ctx, db.HasOpenAssignmentsParams{OrganisationID: o.id, MembershipID: member.ID})
		if err != nil {
			return "", err
		}
		if busy {
			return "", lifecycle.error()
		}
		action = "suspended"
	} else if member.State == "suspended" && state == "active" {
		action = "resumed"
	}
	if wasAdmin && member.State == "active" && (!isAdmin || state != "active") {
		count, err := o.queries.ActiveAdministratorCount(ctx, o.id)
		if err != nil {
			return "", err
		}
		if count <= 1 {
			return "", lastAdministrator.error()
		}
	}
	return action, nil
}
