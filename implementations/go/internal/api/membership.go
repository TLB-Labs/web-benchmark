package api

import (
	"context"
	"errors"
	"net/http"

	"github.com/jackc/pgx/v5"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s *Server) listMemberships(r *http.Request, sc scope) (response, error) {
	paging, err := readPaging(r, true)
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	rows, err := sc.queries.ListMemberships(ctx, db.ListMembershipsParams{
		OrganisationID: sc.organisationID, StateFilter: paging.state, PageLimit: paging.limit, PageOffset: paging.offset,
	})
	if err != nil {
		return response{}, err
	}
	total, err := sc.queries.CountMemberships(ctx, db.CountMembershipsParams{OrganisationID: sc.organisationID, StateFilter: paging.state})
	if err != nil {
		return response{}, err
	}
	items := make([]membershipView, 0, len(rows))
	showEmail := sc.require("manage_memberships") == nil
	for _, row := range rows {
		var address *string
		if showEmail {
			address = &row.Email
		}
		items = append(items, representMembership(row.Membership, row.RoleName, row.UserName, address))
	}
	return response{status: 200, body: page[membershipView]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) createMembership(r *http.Request, sc scope) (response, error) {
	if err := sc.require("manage_memberships"); err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	address := body.string("email", true, email)
	roleID := body.id("roleId", true)
	if err := body.finish(); err != nil {
		return response{}, err
	}
	ctx, q := r.Context(), sc.queries
	// Registration locks email before organisation too. Refresh grants once
	// the locks are held in case another command changed them while waiting.
	if err := q.LockEmail(ctx, *address); err != nil {
		return response{}, err
	}
	if err := sc.lockAndRefresh(ctx); err != nil {
		return response{}, err
	}
	if err := sc.require("manage_memberships"); err != nil {
		return response{}, err
	}
	role, err := q.GetRole(ctx, db.GetRoleParams{OrganisationID: sc.organisationID, ID: *roleID})
	if err != nil {
		return response{}, missingRecord(err)
	}
	if err := sc.delegate(role.Permissions); err != nil {
		return response{}, err
	}

	at := s.clock.now()
	params := db.CreateMembershipParams{
		OrganisationID: sc.organisationID, RoleID: *roleID, InvitedEmail: address, State: "invited", CommandTime: at,
	}
	var userName *string
	user, err := q.FindUserByEmail(ctx, *address)
	switch {
	case err == nil:
		params.UserID, params.InvitedEmail, params.State = &user.ID, nil, "active"
		userName = &user.Name
	case !errors.Is(err, pgx.ErrNoRows):
		return response{}, err
	}
	exists, err := q.MembershipExists(ctx, db.MembershipExistsParams{
		OrganisationID: sc.organisationID, UserID: params.UserID, Email: address,
	})
	if err != nil {
		return response{}, err
	}
	if exists {
		return response{}, duplicateMembership.with()
	}
	member, err := insertMembership(ctx, q, params)
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "membership", member.ID, "created", nil, membershipValues(member, userName, *address)); err != nil {
		return response{}, err
	}
	return response{status: 201, body: representMembership(member, role.Role.Name, userName, address),
		location: "/organisations/" + publicID(sc.organisationID) + "/memberships/" + publicID(member.ID)}, nil
}

func insertMembership(ctx context.Context, q *db.Queries, params db.CreateMembershipParams) (db.Membership, error) {
	member, err := q.CreateMembership(ctx, params)
	if err != nil {
		err = uniqueConflict(err, "memberships_user_id_organisation_id_key", duplicateMembership)
		return db.Membership{}, uniqueConflict(err, "memberships_pending_email_key", duplicateMembership)
	}
	err = q.MarkRoleHeld(ctx, db.MarkRoleHeldParams{OrganisationID: params.OrganisationID, ID: params.RoleID})
	return member, err
}

func (s *Server) updateMembership(r *http.Request, sc scope) (response, error) {
	id, err := pathID(r, "membershipId")
	if err != nil {
		return response{}, err
	}
	ctx, q := r.Context(), sc.queries
	// Share this row lock with commands that assign work to a membership.
	if _, err := q.LockMembership(ctx, db.LockMembershipParams{OrganisationID: sc.organisationID, ID: id}); err != nil {
		return response{}, missingRecord(err)
	}
	current, err := q.GetMembership(ctx, db.GetMembershipParams{OrganisationID: sc.organisationID, ID: id})
	if err != nil {
		return response{}, missingRecord(err)
	}
	if err := sc.require("manage_memberships"); err != nil {
		return response{}, err
	}
	if err := sc.delegate(current.Permissions); err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	version := body.version()
	roleID := body.id("roleId", false)
	state := body.string("state", false, enum("active", "suspended"))
	body.patchHasChange(roleID != nil || state != nil)
	if err := body.finish(); err != nil {
		return response{}, err
	}

	member := current.Membership
	nextRoleID, nextRoleName, nextAdministrator := member.RoleID, current.RoleName, current.IsAdministrator
	if roleID != nil && *roleID != member.RoleID {
		role, err := q.GetRole(ctx, db.GetRoleParams{OrganisationID: sc.organisationID, ID: *roleID})
		if err != nil {
			return response{}, missingRecord(err)
		}
		if err := sc.delegate(role.Permissions); err != nil {
			return response{}, err
		}
		nextRoleID, nextRoleName, nextAdministrator = *roleID, role.Role.Name, role.Role.IsAdministrator
	}
	if member.Version != version {
		return response{}, stale.with()
	}
	if state != nil && member.State == "invited" {
		return response{}, lifecycle.with()
	}

	nextState := member.State
	if state != nil {
		nextState = *state
	}
	suspending := member.State == "active" && nextState == "suspended"
	if suspending {
		busy, err := q.MembershipHasUnfinishedWork(ctx, db.MembershipHasUnfinishedWorkParams{
			OrganisationID: sc.organisationID, MembershipID: member.ID,
		})
		if err != nil {
			return response{}, err
		}
		if busy {
			return response{}, lifecycle.with()
		}
	}
	if member.State == "active" && current.IsAdministrator && (!nextAdministrator || nextState != "active") {
		active, err := q.CountActiveAdministrators(ctx, sc.organisationID)
		if err != nil {
			return response{}, err
		}
		if active <= 1 {
			return response{}, lastAdministrator.with()
		}
	}
	if member.State == nextState && member.RoleID == nextRoleID {
		return response{status: 200, body: representMembership(member, current.RoleName, current.UserName, &current.Email)}, nil
	}

	at := s.clock.now()
	updated, err := q.UpdateMembership(ctx, db.UpdateMembershipParams{
		OrganisationID: sc.organisationID, ID: id, RoleID: nextRoleID, State: nextState, UpdatedAt: at,
	})
	if err != nil {
		return response{}, err
	}
	if member.RoleID != nextRoleID {
		if err := q.MarkRoleHeld(ctx, db.MarkRoleHeldParams{OrganisationID: sc.organisationID, ID: nextRoleID}); err != nil {
			return response{}, err
		}
	}
	action := "updated"
	if suspending {
		action = "suspended"
	} else if member.State == "suspended" && nextState == "active" {
		action = "resumed"
	}
	if err := sc.activity(at).record(ctx, "membership", id, action,
		membershipValues(member, current.UserName, current.Email), membershipValues(updated, current.UserName, current.Email)); err != nil {
		return response{}, err
	}

	if err := sc.refreshActor(ctx); err != nil {
		var p *problem
		if errors.As(err, &p) && p.Status == 404 {
			return response{status: 204}, nil
		}
		return response{}, err
	}
	var address *string
	if sc.require("manage_memberships") == nil {
		address = &current.Email
	}
	return response{status: 200, body: representMembership(updated, nextRoleName, current.UserName, address)}, nil
}
