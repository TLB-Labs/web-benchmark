package directory

import (
	"context"
	"encoding/json"
	"slices"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

type Role struct {
	models.Role
	Permissions []string
}

func FindRole(ctx context.Context, organisationID, id int64) (Role, error) {
	row, err := model.Query[models.Role]().Where("organisation_id", "=", organisationID).Where("id", "=", id).First(ctx)
	if err != nil {
		return Role{}, err
	}
	grants, err := Grants(ctx, organisationID, id)
	return Role{Role: row, Permissions: grants}, err
}

func ListRoles(ctx context.Context, organisationID int64, page Page) ([]Role, int, error) {
	query := db.Table("roles").Where("organisation_id", "=", organisationID)
	total, err := query.Count(ctx)
	if err != nil {
		return nil, 0, err
	}
	rows, err := Latest(query.Select("roles.*").SelectRaw(grantsJSON), "roles.id", "roles.created_at", page).Get[struct {
		models.Role
		GrantsJSON string
	}](ctx)
	if err != nil {
		return nil, 0, err
	}
	roles := make([]Role, 0, len(rows))
	for _, row := range rows {
		role := Role{Role: row.Role}
		if err := json.Unmarshal([]byte(row.GrantsJSON), &role.Permissions); err != nil {
			return nil, 0, err
		}
		roles = append(roles, role)
	}
	return roles, total, nil
}

// The role identifiers in both callers come from a same-organisation role row.
const grantsJSON = `(
	SELECT coalesce(json_agg(p.name ORDER BY p.id), '[]'::json)::text
	FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
	WHERE rp.organisation_id = roles.organisation_id AND rp.role_id = roles.id
) AS grants_json`

func roleValues(role Role) values {
	return values{"name": role.Name, "permissions": role.Permissions}
}

func roleNameTaken(ctx context.Context, orgID, exceptID int64, name string) (bool, error) {
	return db.Table("roles").Where("organisation_id", "=", orgID).Where("id", "<>", exceptID).
		WhereRaw(`lower(btrim(name) COLLATE "C") = lower(?::text COLLATE "C")`, name).Exists(ctx)
}

func insertRole(ctx context.Context, orgID int64, name string, grants []string, administrator bool, now time.Time) (Role, error) {
	row := models.Role{
		Versioned:      models.Versioned{Record: models.Record{CreatedAt: now, UpdatedAt: now}},
		OrganisationID: orgID, Name: name, IsAdministrator: administrator, EverHeld: administrator,
	}
	if err := model.Create(ctx, &row); err != nil {
		return Role{}, err
	}
	return Role{Role: row, Permissions: grants}, replaceGrants(ctx, orgID, row.ID, grants)
}

func CreateRole(ctx context.Context, actor Actor, name string, grants []string) (Role, error) {
	orgID := actor.Membership.OrganisationID
	taken, err := roleNameTaken(ctx, orgID, 0, name)
	if err != nil {
		return Role{}, err
	}
	if taken {
		return Role{}, ErrDuplicateName
	}
	now := commandTime()
	role, err := insertRole(ctx, orgID, name, grants, false, now)
	if err != nil {
		return role, err
	}
	return role, recordActivity(ctx, actor.Membership.ID, orgID, now, "role", "created", role.ID, nil, roleValues(role))
}

func UpdateRole(ctx context.Context, actor Actor, current Role, version int32, name *string, grants []string) (Role, error) {
	if version != current.Version {
		return current, ErrStaleVersion
	}
	if current.IsAdministrator {
		return current, ErrLifecycle
	}
	after := current
	if name != nil {
		after.Name = *name
	}
	if grants != nil {
		after.Permissions = grants
	}
	changedGrants := !slices.Equal(current.Permissions, after.Permissions)
	if current.Name == after.Name && !changedGrants {
		return current, nil
	}

	orgID := actor.Membership.OrganisationID
	taken, err := roleNameTaken(ctx, orgID, current.ID, after.Name)
	if err != nil {
		return current, err
	}
	if taken {
		return current, ErrDuplicateName
	}
	after.Version++
	after.UpdatedAt = commandTime()
	_, err = db.Table("roles").Where("organisation_id", "=", orgID).Where("id", "=", current.ID).Update(ctx, db.Values{
		"name": after.Name, "version": after.Version, "updated_at": after.UpdatedAt,
	})
	if err != nil {
		return current, err
	}
	if changedGrants {
		if err := replaceGrants(ctx, orgID, current.ID, after.Permissions); err != nil {
			return current, err
		}
	}
	return after, recordActivity(ctx, actor.Membership.ID, orgID, after.UpdatedAt,
		"role", "updated", current.ID, roleValues(current), roleValues(after))
}

func DeleteRole(ctx context.Context, actor Actor, role Role, version int32) error {
	if version != role.Version {
		return ErrStaleVersion
	}
	if role.IsAdministrator || role.EverHeld {
		return ErrLifecycle
	}
	orgID := actor.Membership.OrganisationID
	_, err := db.Table("roles").Where("organisation_id", "=", orgID).Where("id", "=", role.ID).Delete(ctx)
	if err != nil {
		return err
	}
	return recordActivity(ctx, actor.Membership.ID, orgID, commandTime(), "role", "deleted", role.ID, roleValues(role), nil)
}
