package directory

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

func Register(ctx context.Context, name, email, passwordHash string, settings *OrganisationSettings) (models.User, error) {
	return db.TransactionValue(ctx, func(ctx context.Context) (models.User, error) {
		if err := LockEmail(ctx, email); err != nil {
			return models.User{}, err
		}
		exists, err := db.Table("users").WhereRaw(`lower(btrim(email) COLLATE "C") = ?`, email).Exists(ctx)
		if err != nil {
			return models.User{}, err
		}
		if exists {
			return models.User{}, ErrDuplicateEmail
		}
		pending, err := db.Table("memberships").Select("organisation_id", "id").
			WhereRaw(`lower(btrim(invited_email) COLLATE "C") = ?`, email).
			Where("state", "=", "invited").OrderBy("organisation_id").Get[struct {
			OrganisationID int64
			ID             int64
		}](ctx)
		if err != nil {
			return models.User{}, err
		}
		switch {
		case len(pending) == 0 && settings == nil:
			return models.User{}, ErrOrganisationNeeded
		case len(pending) > 0 && settings != nil:
			return models.User{}, ErrOrganisationInvited
		}

		// Registration can link invitations in several organisations. Acquire
		// their locks in ID order before taking any membership locks.
		for _, invite := range pending {
			if err := LockOrganisation(ctx, invite.OrganisationID); err != nil {
				return models.User{}, err
			}
		}
		now := commandTime()
		user := models.User{Record: models.Record{CreatedAt: now, UpdatedAt: now}, Name: name, Email: email, PasswordHash: passwordHash}
		if err := model.Create(ctx, &user); err != nil {
			return models.User{}, err
		}
		if settings != nil {
			return user, foundOrganisation(ctx, user, *settings)
		}

		for _, invite := range pending {
			if err := LockMembership(ctx, invite.OrganisationID, invite.ID); err != nil {
				return models.User{}, err
			}
			before, err := FindMembership(ctx, invite.OrganisationID, invite.ID)
			if err != nil {
				return models.User{}, err
			}
			after := before
			after.UserID, after.Name, after.InvitedEmail, after.State = &user.ID, &user.Name, nil, "active"
			after.Version++
			_, err = db.Table("memberships").Where("organisation_id", "=", invite.OrganisationID).
				Where("id", "=", invite.ID).Update(ctx, db.Values{
				"user_id": user.ID, "invited_email": nil, "state": "active",
				"version": after.Version, "updated_at": now,
			})
			if err != nil {
				return models.User{}, err
			}
			if err := markRoleHeld(ctx, invite.OrganisationID, after.RoleID); err != nil {
				return models.User{}, err
			}
			if err := recordActivity(ctx, invite.ID, invite.OrganisationID, now, "membership", "activated",
				invite.ID, membershipValues(before), membershipValues(after)); err != nil {
				return models.User{}, err
			}
		}
		return user, nil
	})
}

func foundOrganisation(ctx context.Context, user models.User, settings OrganisationSettings) error {
	now := user.CreatedAt
	organisation := models.Organisation{
		Versioned: models.Versioned{Record: models.Record{CreatedAt: now, UpdatedAt: now}},
		Name:      settings.Name, Currency: settings.Currency, TimeZone: settings.TimeZone,
	}
	if err := model.Create(ctx, &organisation); err != nil {
		return err
	}
	if err := db.Table("work_order_counters").Insert(ctx, db.Values{
		"organisation_id": organisation.ID, "created_at": now, "updated_at": now,
	}); err != nil {
		return err
	}

	starting := []struct {
		name        string
		permissions []string
	}{
		{"Administrator", PermissionNames()},
		{"Manager", PermissionNames()[3:]},
		{"Technician", []string{"be_assigned_tasks", "contribute"}},
		{"Viewer", []string{"see_all_work", "see_reports"}},
	}
	roles := make([]Role, 0, len(starting))
	for i, starter := range starting {
		role, err := insertRole(ctx, organisation.ID, starter.name, starter.permissions, i == 0, now)
		if err != nil {
			return err
		}
		roles = append(roles, role)
	}
	member, err := insertMembership(ctx, organisation.ID, &user, user.Email, roles[0], now)
	if err != nil {
		return err
	}
	if err := recordActivity(ctx, member.ID, organisation.ID, now, "organisation", "created",
		organisation.ID, nil, organisationValues(organisation)); err != nil {
		return err
	}
	for _, role := range roles {
		if err := recordActivity(ctx, member.ID, organisation.ID, now, "role", "created", role.ID, nil, roleValues(role)); err != nil {
			return err
		}
	}
	return recordActivity(ctx, member.ID, organisation.ID, now, "membership", "created", member.ID, nil, membershipValues(member))
}
