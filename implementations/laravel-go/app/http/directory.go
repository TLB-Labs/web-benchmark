package httpapi

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/auth"
	"go.laravel.com/db"
	"go.laravel.com/web"
)

func getOrganisation(r *web.Request) *web.Response {
	org, err := directory.Organisation(r, scope(r).actor.Membership.OrganisationID)
	if err != nil {
		return fail(err)
	}
	return web.JSON(organisationRepresentation(org))
}

func (h Handlers) updateOrganisation(r *web.Request) *web.Response {
	input := jsonBody(r)
	version := input.version()
	name := input.name("name", false, 120)
	zone := input.timeZone(h.TimeZones, false)
	input.requireChange(name != nil || zone != nil)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	org, err := directory.UpdateSettings(r, scope(r).actor, version, name, zone)
	if err != nil {
		return fail(err)
	}
	return web.JSON(organisationRepresentation(org))
}

func listMemberships(r *web.Request) *web.Response {
	page, err := pagination(r, true)
	if err != nil {
		return fail(err)
	}
	actor := scope(r).actor
	showEmail, err := auth.Can(r, actor.MayUse(directory.ManageMemberships))
	if err != nil {
		return fail(err)
	}
	rows, total, err := directory.ListMemberships(r, actor.Membership.OrganisationID, page)
	if err != nil {
		return fail(err)
	}
	items := make([]membershipView, 0, len(rows))
	for _, row := range rows {
		items = append(items, membershipRepresentation(row, showEmail))
	}
	return web.JSON(pageView[membershipView]{items, page.Offset, page.Limit, total})
}

func createMembership(r *web.Request) *web.Response {
	input := jsonBody(r)
	email, roleID := input.email(), input.id("roleId", true)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	orgID, err := pathID(r, "organisationId")
	if err != nil {
		return fail(err)
	}
	membership, err := db.TransactionValue(r, func(ctx context.Context) (directory.Membership, error) {
		if err := directory.LockEmail(ctx, *email); err != nil {
			return directory.Membership{}, err
		}
		if err := directory.LockOrganisation(ctx, orgID); err != nil {
			return directory.Membership{}, err
		}
		check := directoryRoute{permission: directory.ManageMemberships}
		resolved, err := check.resolve(ctx, r, orgID, auth.User[models.User](r).ID)
		if err != nil {
			return directory.Membership{}, err
		}
		role, err := directory.FindRole(ctx, orgID, *roleID)
		if err != nil {
			return directory.Membership{}, err
		}
		if err := auth.Authorize(ctx, resolved.actor.MayUse(role.Permissions...)); err != nil {
			return directory.Membership{}, err
		}
		return directory.AddMembership(ctx, resolved.actor, *email, role)
	})
	if err != nil {
		return fail(err)
	}
	return web.Created(membershipRepresentation(membership, true)).
		WithHeader("Location", "/organisations/"+wireID(orgID)+"/memberships/"+wireID(membership.ID))
}

func updateMembership(r *web.Request) *web.Response {
	input := jsonBody(r)
	version := input.version()
	roleID := input.id("roleId", false)
	state := input.choice("state", false, "active", "suspended")
	input.requireChange(roleID != nil || state != nil)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	resolved := scope(r)
	proposed := resolved.currentRole
	if roleID != nil && *roleID != proposed.ID {
		role, err := directory.FindRole(r, resolved.actor.Membership.OrganisationID, *roleID)
		if err != nil {
			return fail(err)
		}
		if err := auth.Authorize(r, resolved.actor.MayUse(role.Permissions...)); err != nil {
			return fail(err)
		}
		proposed = role
	}
	updated, err := directory.UpdateMembership(r, resolved.actor, resolved.membership, resolved.currentRole, proposed, version, state)
	if err != nil {
		return fail(err)
	}
	actor := resolved.actor
	if updated.ID == actor.Membership.ID {
		if updated.State != "active" {
			return web.NoContent()
		}
		actor.Membership, actor.Grants = updated.Membership, proposed.Permissions
	}
	showEmail, err := auth.Can(r, actor.MayUse(directory.ManageMemberships))
	if err != nil {
		return fail(err)
	}
	return web.JSON(membershipRepresentation(updated, showEmail))
}

func listRoles(r *web.Request) *web.Response {
	page, err := pagination(r, false)
	if err != nil {
		return fail(err)
	}
	rows, total, err := directory.ListRoles(r, scope(r).actor.Membership.OrganisationID, page)
	if err != nil {
		return fail(err)
	}
	items := make([]roleView, 0, len(rows))
	for _, row := range rows {
		items = append(items, roleRepresentation(row))
	}
	return web.JSON(pageView[roleView]{items, page.Offset, page.Limit, total})
}

func createRole(r *web.Request) *web.Response {
	input := jsonBody(r)
	name, grants := input.name("name", true, 80), input.permissions(true)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	actor := scope(r).actor
	if err := auth.Authorize(r, actor.MayUse(grants...)); err != nil {
		return fail(err)
	}
	role, err := directory.CreateRole(r, actor, *name, grants)
	if err != nil {
		return fail(err)
	}
	return web.Created(roleRepresentation(role)).
		WithHeader("Location", "/organisations/"+wireID(role.OrganisationID)+"/roles/"+wireID(role.ID))
}

func updateRole(r *web.Request) *web.Response {
	input := jsonBody(r)
	version := input.version()
	name, grants := input.name("name", false, 80), input.permissions(false)
	input.requireChange(name != nil || grants != nil)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	resolved := scope(r)
	if err := auth.Authorize(r, resolved.actor.MayUse(grants...)); err != nil {
		return fail(err)
	}
	role, err := directory.UpdateRole(r, resolved.actor, resolved.currentRole, version, name, grants)
	if err != nil {
		return fail(err)
	}
	return web.JSON(roleRepresentation(role))
}

func deleteRole(r *web.Request) *web.Response {
	version, err := deleteVersion(r)
	if err != nil {
		return fail(err)
	}
	resolved := scope(r)
	if err := directory.DeleteRole(r, resolved.actor, resolved.currentRole, version); err != nil {
		return fail(err)
	}
	return web.NoContent()
}
