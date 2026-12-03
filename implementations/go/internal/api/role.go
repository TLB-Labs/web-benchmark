package api

import (
	"context"
	"encoding/json"
	"math"
	"net/http"
	"slices"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (b *body) permissions(required bool) []string {
	raw := b.take("permissions", required)
	if raw == nil {
		return nil
	}
	if raw[0] != '[' {
		b.reject("permissions", "invalid_type")
		return nil
	}
	var entries []json.RawMessage
	if err := json.Unmarshal(raw, &entries); err != nil {
		b.reject("permissions", "invalid_type")
		return nil
	}

	seen := make(map[string]bool, len(permissionCatalogue))
	for i, entry := range entries {
		pointer := b.prefix + "/permissions/" + strconv.Itoa(i)
		var grant string
		switch {
		case entry[0] != '"' || json.Unmarshal(entry, &grant) != nil:
			b.fields = append(b.fields, field("body", pointer, "invalid_type"))
		case !slices.Contains(permissionCatalogue, grant):
			b.fields = append(b.fields, field("body", pointer, "invalid_value"))
		case seen[grant]:
			b.fields = append(b.fields, field("body", pointer, "duplicate"))
		default:
			seen[grant] = true
		}
	}
	grants := make([]string, 0, len(seen))
	for _, grant := range permissionCatalogue {
		if seen[grant] {
			grants = append(grants, grant)
		}
	}
	return grants
}

func (s *Server) listRoles(r *http.Request, sc scope) (response, error) {
	paging, err := readPaging(r, false)
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	rows, err := sc.queries.ListRoles(ctx, db.ListRolesParams{
		OrganisationID: sc.organisationID, PageOffset: paging.offset, PageLimit: paging.limit,
	})
	if err != nil {
		return response{}, err
	}
	total, err := sc.queries.CountRoles(ctx, sc.organisationID)
	if err != nil {
		return response{}, err
	}
	items := make([]roleView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representRole(row.Role, row.Permissions))
	}
	return response{status: 200, body: page[roleView]{items, paging.offset, paging.limit, total}}, nil
}

func (s *Server) createRole(r *http.Request, sc scope) (response, error) {
	if err := sc.require("manage_roles"); err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	roleName := body.string("name", true, name(80))
	grants := body.permissions(true)
	if err := body.finish(); err != nil {
		return response{}, err
	}
	if err := sc.delegate(grants); err != nil {
		return response{}, err
	}

	ctx, at := r.Context(), s.clock.now()
	role, err := insertRole(ctx, sc.queries, sc.organisationID, *roleName, grants, false, at)
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).record(ctx, "role", role.ID, "created", nil, roleValues(role, grants)); err != nil {
		return response{}, err
	}
	return response{status: 201, body: representRole(role, grants),
		location: "/organisations/" + publicID(sc.organisationID) + "/roles/" + publicID(role.ID)}, nil
}

func insertRole(ctx context.Context, q *db.Queries, orgID int64, name string, grants []string, administrator bool, at time.Time) (db.Role, error) {
	role, err := q.CreateRole(ctx, db.CreateRoleParams{OrganisationID: orgID, Name: name, IsAdministrator: administrator, CommandTime: at})
	if err != nil {
		return db.Role{}, uniqueConflict(err, "roles_organisation_name_key", duplicateName)
	}
	err = addGrants(ctx, q, role, grants, at)
	return role, err
}

func addGrants(ctx context.Context, q *db.Queries, role db.Role, grants []string, at time.Time) error {
	if len(grants) == 0 {
		return nil
	}
	return q.AddRoleGrants(ctx, db.AddRoleGrantsParams{
		OrganisationID: role.OrganisationID, RoleID: role.ID, AddedGrants: grants, CommandTime: at,
	})
}

func roleForCommand(r *http.Request, sc scope) (db.GetRoleRow, error) {
	id, err := pathID(r, "roleId")
	if err != nil {
		return db.GetRoleRow{}, err
	}
	role, err := sc.queries.GetRole(r.Context(), db.GetRoleParams{OrganisationID: sc.organisationID, ID: id})
	if err != nil {
		return db.GetRoleRow{}, missingRecord(err)
	}
	if err := sc.require("manage_roles"); err != nil {
		return db.GetRoleRow{}, err
	}
	return role, sc.delegate(role.Permissions)
}

func (s *Server) updateRole(r *http.Request, sc scope) (response, error) {
	current, err := roleForCommand(r, sc)
	if err != nil {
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
	roleName := body.string("name", false, name(80))
	grants := body.permissions(false)
	body.patchHasChange(roleName != nil || grants != nil)
	if err := body.finish(); err != nil {
		return response{}, err
	}
	if err := sc.delegate(grants); err != nil {
		return response{}, err
	}

	role := current.Role
	if role.Version != version {
		return response{}, stale.with()
	}
	if role.IsAdministrator {
		return response{}, lifecycle.with()
	}
	nextName := role.Name
	if roleName != nil {
		nextName = *roleName
	}
	if grants == nil {
		grants = current.Permissions
	}
	if role.Name == nextName && slices.Equal(current.Permissions, grants) {
		return response{status: 200, body: representRole(role, current.Permissions)}, nil
	}

	ctx, q, at := r.Context(), sc.queries, s.clock.now()
	updated, err := q.UpdateRole(ctx, db.UpdateRoleParams{
		OrganisationID: sc.organisationID, ID: role.ID, Name: nextName, UpdatedAt: at,
	})
	if err != nil {
		return response{}, uniqueConflict(err, "roles_organisation_name_key", duplicateName)
	}
	if removed := grantDifference(current.Permissions, grants); len(removed) != 0 {
		if err := q.RemoveRoleGrants(ctx, db.RemoveRoleGrantsParams{
			OrganisationID: sc.organisationID, RoleID: role.ID, RemovedGrants: removed,
		}); err != nil {
			return response{}, err
		}
	}
	if err := addGrants(ctx, q, updated, grantDifference(grants, current.Permissions), at); err != nil {
		return response{}, err
	}
	err = sc.activity(at).record(ctx, "role", role.ID, "updated", roleValues(role, current.Permissions), roleValues(updated, grants))
	return response{status: 200, body: representRole(updated, grants)}, err
}

func grantDifference(grants, keep []string) []string {
	var result []string
	for _, grant := range grants {
		if !slices.Contains(keep, grant) {
			result = append(result, grant)
		}
	}
	return result
}

func (s *Server) deleteRole(r *http.Request, sc scope) (response, error) {
	current, err := roleForCommand(r, sc)
	if err != nil {
		return response{}, err
	}
	params, err := query(r, map[string]queryCheck{"version": queryInteger(1, math.MaxInt32)}, "version")
	if err != nil {
		return response{}, err
	}
	version, _ := strconv.ParseInt(params["version"], 10, 32)
	role := current.Role
	if role.Version != int32(version) {
		return response{}, stale.with()
	}
	if role.IsAdministrator || role.EverHeld {
		return response{}, lifecycle.with()
	}

	ctx, at := r.Context(), s.clock.now()
	if err := sc.queries.DeleteRole(ctx, db.DeleteRoleParams{OrganisationID: sc.organisationID, ID: role.ID}); err != nil {
		return response{}, err
	}
	err = sc.activity(at).record(ctx, "role", role.ID, "deleted", roleValues(role, current.Permissions), nil)
	return response{status: 204}, err
}
