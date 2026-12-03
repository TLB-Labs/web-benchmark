package directory

import (
	"context"
	"errors"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

type Membership struct {
	models.Membership
	Name     *string
	Email    string
	RoleName string
}

type MyMembership struct {
	Membership
	OrganisationName string
	GrantsJSON       string
}

func membershipRows() *db.Query {
	return db.Table("memberships").
		JoinOn("roles", func(on *db.Query) *db.Query {
			return on.WhereColumn("roles.organisation_id", "=", "memberships.organisation_id").
				WhereColumn("roles.id", "=", "memberships.role_id")
		}).
		LeftJoin("users", "users.id", "=", "memberships.user_id").
		Select("memberships.*", "users.name", "roles.name as role_name").
		SelectRaw(`lower(btrim(coalesce(users.email, memberships.invited_email)) COLLATE "C") AS email`)
}

func FindMembership(ctx context.Context, orgID, id int64) (Membership, error) {
	return membershipRows().Where("memberships.organisation_id", "=", orgID).Where("memberships.id", "=", id).First[Membership](ctx)
}

func LockMembership(ctx context.Context, orgID, id int64) error {
	_, err := model.Query[models.Membership]().Where("organisation_id", "=", orgID).Where("id", "=", id).LockForUpdate().First(ctx)
	return err
}

func ListMemberships(ctx context.Context, organisationID int64, page Page) ([]Membership, int, error) {
	query := db.Table("memberships").Where("memberships.organisation_id", "=", organisationID)
	rows := membershipRows().Where("memberships.organisation_id", "=", organisationID)
	if page.State != "" {
		query = query.Where("memberships.state", "=", page.State)
		rows = rows.Where("memberships.state", "=", page.State)
	}
	total, err := query.Count(ctx)
	if err != nil {
		return nil, 0, err
	}
	members, err := Latest(rows, "memberships.id", "memberships.created_at", page).Get[Membership](ctx)
	return members, total, err
}

func ListMyMemberships(ctx context.Context, userID int64, page Page) ([]MyMembership, int, error) {
	query := db.Table("memberships").Where("memberships.user_id", "=", userID)
	rows := membershipRows().Where("memberships.user_id", "=", userID).
		Join("organisations", "organisations.id", "=", "memberships.organisation_id").
		Select("organisations.name as organisation_name").SelectRaw(grantsJSON)
	if page.State != "" {
		query = query.Where("memberships.state", "=", page.State)
		rows = rows.Where("memberships.state", "=", page.State)
	}
	total, err := query.Count(ctx)
	if err != nil {
		return nil, 0, err
	}
	members, err := Latest(rows, "memberships.id", "memberships.created_at", page).Get[MyMembership](ctx)
	return members, total, err
}

func membershipValues(membership Membership) values {
	var userID *string
	if membership.UserID != nil {
		id := idString(*membership.UserID)
		userID = &id
	}
	return values{
		"userId": userID, "name": membership.Name, "email": membership.Email,
		"roleId": idString(membership.RoleID), "state": membership.State,
	}
}

func markRoleHeld(ctx context.Context, orgID, roleID int64) error {
	// ever_held is internal bookkeeping, independent of public role version and time.
	_, err := db.Table("roles").Where("organisation_id", "=", orgID).Where("id", "=", roleID).
		Where("ever_held", "=", false).Update(ctx, db.Values{"ever_held": true})
	return err
}

func insertMembership(ctx context.Context, orgID int64, user *models.User, email string, role Role, now time.Time) (Membership, error) {
	row := Membership{
		Membership: models.Membership{
			Versioned:      models.Versioned{Record: models.Record{CreatedAt: now, UpdatedAt: now}},
			OrganisationID: orgID, RoleID: role.ID, State: "invited", InvitedEmail: &email,
		},
		Email: email, RoleName: role.Name,
	}
	if user != nil {
		row.UserID, row.InvitedEmail, row.State, row.Name = &user.ID, nil, "active", &user.Name
	}
	if err := model.Create(ctx, &row.Membership); err != nil {
		return row, err
	}
	return row, markRoleHeld(ctx, orgID, role.ID)
}

func AddMembership(ctx context.Context, actor Actor, email string, role Role) (Membership, error) {
	orgID := actor.Membership.OrganisationID
	row, err := UserByEmail(ctx, email)
	var user *models.User
	if err == nil {
		user = &row
	} else if _, missing := errors.AsType[*db.NotFoundError](err); !missing {
		return Membership{}, err
	}
	existing := db.Table("memberships").Where("organisation_id", "=", orgID)
	if user == nil {
		existing = existing.WhereRaw(`lower(btrim(invited_email) COLLATE "C") = ?`, email).Where("state", "=", "invited")
	} else {
		existing = existing.Where("user_id", "=", user.ID)
	}
	present, err := existing.Exists(ctx)
	if err != nil {
		return Membership{}, err
	}
	if present {
		return Membership{}, ErrDuplicateMembership
	}

	now := commandTime()
	membership, err := insertMembership(ctx, orgID, user, email, role, now)
	if err != nil {
		return membership, err
	}
	return membership, recordActivity(ctx, actor.Membership.ID, orgID, now,
		"membership", "created", membership.ID, nil, membershipValues(membership))
}

func UpdateMembership(ctx context.Context, actor Actor, current Membership, currentRole, proposedRole Role, version int32, state *string) (Membership, error) {
	if version != current.Version {
		return current, ErrStaleVersion
	}
	if state != nil && current.State == "invited" {
		return current, ErrLifecycle
	}
	after := current
	after.RoleID, after.RoleName = proposedRole.ID, proposedRole.Name
	if state != nil {
		after.State = *state
	}
	if current.RoleID == after.RoleID && current.State == after.State {
		return current, nil
	}

	orgID := actor.Membership.OrganisationID
	action := "updated"
	if current.State != after.State {
		action = "resumed"
		if after.State == "suspended" {
			action = "suspended"
			unresolved, err := unresolvedWork(ctx, orgID, current.ID)
			if err != nil {
				return current, err
			}
			if unresolved {
				return current, ErrLifecycle
			}
		}
	}
	if currentRole.IsAdministrator && current.State == "active" && (!proposedRole.IsAdministrator || after.State != "active") {
		other, err := db.Table("memberships").Where("organisation_id", "=", orgID).
			Where("role_id", "=", currentRole.ID).Where("state", "=", "active").Where("id", "<>", current.ID).Exists(ctx)
		if err != nil {
			return current, err
		}
		if !other {
			return current, ErrLastAdministrator
		}
	}
	after.Version++
	after.UpdatedAt = commandTime()
	_, err := db.Table("memberships").Where("organisation_id", "=", orgID).Where("id", "=", current.ID).Update(ctx, db.Values{
		"role_id": after.RoleID, "state": after.State, "version": after.Version, "updated_at": after.UpdatedAt,
	})
	if err != nil {
		return current, err
	}
	if current.RoleID != after.RoleID {
		if err := markRoleHeld(ctx, orgID, after.RoleID); err != nil {
			return current, err
		}
	}
	return after, recordActivity(ctx, actor.Membership.ID, orgID, after.UpdatedAt,
		"membership", action, current.ID, membershipValues(current), membershipValues(after))
}

func unresolvedWork(ctx context.Context, organisationID, membershipID int64) (bool, error) {
	owns, err := db.Table("work_orders").Where("organisation_id", "=", organisationID).
		Where("owner_membership_id", "=", membershipID).WhereNotIn("state", []string{"closed", "cancelled"}).Exists(ctx)
	if err != nil || owns {
		return owns, err
	}
	return db.Table("tasks").Where("organisation_id", "=", organisationID).
		Where("assignee_membership_id", "=", membershipID).WhereIn("state", []string{"to_do", "in_progress", "blocked"}).Exists(ctx)
}
