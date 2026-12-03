package directory

import (
	"context"
	"slices"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/auth"
	"go.laravel.com/db"
)

const (
	UpdateOrganisation = "update_organisation"
	ManageMemberships  = "manage_memberships"
	ManageRoles        = "manage_roles"
)

var permissionCatalogue = []string{
	UpdateOrganisation, ManageMemberships, ManageRoles,
	"manage_customers", "manage_projects", "see_all_work",
	"manage_work_orders", "approve_work_orders", "sign_off_work_orders",
	"own_work_orders", "be_assigned_tasks", "contribute", "see_activity_log", "see_reports",
}

func PermissionNames() []string { return slices.Clone(permissionCatalogue) }

func OrderedPermissions(names []string) []string {
	result := make([]string, 0, len(names))
	for _, name := range permissionCatalogue {
		if slices.Contains(names, name) {
			result = append(result, name)
		}
	}
	return result
}

func Grants(ctx context.Context, organisationID, roleID int64) ([]string, error) {
	names, err := db.Table("role_permissions").
		Join("permissions", "permissions.id", "=", "role_permissions.permission_id").
		Where("role_permissions.organisation_id", "=", organisationID).
		Where("role_permissions.role_id", "=", roleID).
		OrderBy("permissions.id").Pluck[string](ctx, "permissions.name")
	if names == nil && err == nil {
		names = []string{}
	}
	return names, err
}

func replaceGrants(ctx context.Context, organisationID, roleID int64, names []string) error {
	grants := db.Table("role_permissions").Where("organisation_id", "=", organisationID).Where("role_id", "=", roleID)
	if _, err := grants.Delete(ctx); err != nil {
		return err
	}
	if len(names) == 0 {
		return nil
	}
	ids, err := db.Table("permissions").WhereIn("name", names).Pluck[int64](ctx, "id")
	if err != nil {
		return err
	}
	rows := make([]db.Values, 0, len(ids))
	for _, id := range ids {
		rows = append(rows, db.Values{"organisation_id": organisationID, "role_id": roleID, "permission_id": id})
	}
	return db.Table("role_permissions").Insert(ctx, rows...)
}

type Actor struct {
	Membership models.Membership
	Grants     []string
}

// MayUse requires both the operation's grant and every grant being delegated.
func (actor Actor) MayUse(required ...string) auth.Ability[models.User] {
	return func(user *models.User) error {
		if actor.Membership.UserID == nil || *actor.Membership.UserID != user.ID {
			return auth.Deny("Active membership required.")
		}
		for _, grant := range required {
			if !slices.Contains(actor.Grants, grant) {
				return auth.Deny("Required permission missing.")
			}
		}
		return nil
	}
}
