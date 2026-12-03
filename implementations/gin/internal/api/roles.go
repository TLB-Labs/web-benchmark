package api

import (
	"context"
	"math"
	"slices"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (s *server) listRoles(c *gin.Context, org *organisationScope) (result, error) {
	paging, _, err := pageQuery(c, false)
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	rows, err := org.queries.ListOrganisationRoles(ctx, db.ListOrganisationRolesParams{
		OrganisationID: org.id, PageOffset: paging.Offset, PageLimit: paging.Limit,
	})
	if err != nil {
		return result{}, err
	}
	total, err := org.queries.OrganisationRoleCount(ctx, org.id)
	if err != nil {
		return result{}, err
	}
	items := make([]roleResource, 0, len(rows))
	for _, row := range rows {
		items = append(items, roleView(row.Role, row.Grants))
	}
	return ok(page[roleResource]{paging, items, total}), nil
}

func (s *server) createRole(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("manage_roles"); err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var name *string
	var grants []string
	if err := bindJSON(c, func(body *object) {
		name = body.text("name", true, roleName)
		grants = body.permissions(true)
	}); err != nil {
		return result{}, err
	}
	if err := org.mayDelegate(grants); err != nil {
		return result{}, err
	}

	ctx, at := c.Request.Context(), commandTime()
	row, err := createRoleWithGrants(ctx, org.queries, db.InsertRoleParams{OrganisationID: org.id, Name: *name, At: at}, grants)
	if err != nil {
		return result{}, err
	}
	err = org.activity(at).record(ctx, "role", row.ID, "created", nil, roleValues(row, grants))
	return createdIn(org.id, "roles", row.ID, roleView(row, grants)), err
}

func createRoleWithGrants(ctx context.Context, q *db.Queries, input db.InsertRoleParams, grants []string) (db.Role, error) {
	role, err := q.InsertRole(ctx, input)
	if err != nil {
		return db.Role{}, uniqueViolation(err, duplicateName, "roles_organisation_name_key")
	}
	return role, addRoleGrants(ctx, q, role, grants, input.At)
}

func addRoleGrants(ctx context.Context, q *db.Queries, role db.Role, grants []string, at time.Time) error {
	if len(grants) == 0 {
		return nil
	}
	return q.InsertMissingGrants(ctx, db.InsertMissingGrantsParams{
		OrganisationID: role.OrganisationID, RoleID: role.ID, Grants: grants, At: at,
	})
}

func (o *organisationScope) editableRole(c *gin.Context) (db.RoleByIDRow, error) {
	id, err := pathID(c, "roleId")
	if err != nil {
		return db.RoleByIDRow{}, err
	}
	role, err := o.queries.RoleByID(c.Request.Context(), db.RoleByIDParams{OrganisationID: o.id, ID: id})
	if err != nil {
		return db.RoleByIDRow{}, visibleRecord(err)
	}
	if err := o.require("manage_roles"); err != nil {
		return db.RoleByIDRow{}, err
	}
	return role, o.mayDelegate(role.Grants)
}

func (s *server) updateRole(c *gin.Context, org *organisationScope) (result, error) {
	current, err := org.editableRole(c)
	if err != nil {
		return result{}, err
	}
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var version int32
	var name *string
	var grants []string
	if err := bindJSON(c, func(body *object) {
		version = body.version()
		name = body.text("name", false, roleName)
		grants = body.permissions(false)
		body.requireChange(name != nil || grants != nil)
	}); err != nil {
		return result{}, err
	}
	if err := org.mayDelegate(grants); err != nil {
		return result{}, err
	}
	row := current.Role
	if row.Version != version {
		return result{}, stale.error()
	}
	if row.IsAdministrator {
		return result{}, lifecycle.error()
	}
	change := db.EditRoleParams{OrganisationID: org.id, ID: row.ID, Name: row.Name}
	if name != nil {
		change.Name = *name
	}
	if grants == nil {
		grants = current.Grants
	}
	changedGrants := !slices.Equal(grants, current.Grants)
	if !changedGrants && change.Name == row.Name {
		return ok(roleView(row, current.Grants)), nil
	}

	ctx, q := c.Request.Context(), org.queries
	change.UpdatedAt = commandTime()
	after, err := q.EditRole(ctx, change)
	if err != nil {
		return result{}, uniqueViolation(err, duplicateName, "roles_organisation_name_key")
	}
	if changedGrants {
		if err := q.RemoveObsoleteGrants(ctx, db.RemoveObsoleteGrantsParams{OrganisationID: org.id, RoleID: row.ID, Grants: grants}); err != nil {
			return result{}, err
		}
		if err := addRoleGrants(ctx, q, after, grants, change.UpdatedAt); err != nil {
			return result{}, err
		}
	}
	err = org.activity(change.UpdatedAt).record(ctx, "role", row.ID, "updated", roleValues(row, current.Grants), roleValues(after, grants))
	return ok(roleView(after, grants)), err
}

func (s *server) deleteRole(c *gin.Context, org *organisationScope) (result, error) {
	current, err := org.editableRole(c)
	if err != nil {
		return result{}, err
	}
	query, err := validateQuery(c, map[string]queryRule{"version": queryNumber(1, math.MaxInt32)}, "version")
	if err != nil {
		return result{}, err
	}
	version, _ := strconv.ParseInt(query.Get("version"), 10, 32)
	row := current.Role
	if row.Version != int32(version) {
		return result{}, stale.error()
	}
	if row.IsAdministrator || row.EverHeld {
		return result{}, lifecycle.error()
	}
	ctx := c.Request.Context()
	if err := org.queries.RemoveRole(ctx, db.RemoveRoleParams{OrganisationID: org.id, ID: row.ID}); err != nil {
		return result{}, err
	}
	return result{status: 204}, org.activity(commandTime()).record(ctx, "role", row.ID, "deleted", roleValues(row, current.Grants), nil)
}
