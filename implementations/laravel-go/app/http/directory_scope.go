package httpapi

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/auth"
	"go.laravel.com/db"
	"go.laravel.com/web"
)

type directoryKey struct{}

type directoryScope struct {
	actor       directory.Actor
	membership  directory.Membership
	currentRole directory.Role
}

func scope(r *web.Request) directoryScope {
	return r.Value(directoryKey{}).(directoryScope)
}

type directoryAccess uint8

const (
	readSnapshot directoryAccess = iota
	directoryWrite
	workWrite
	notificationWrite
)

type directoryRoute struct {
	permission string
	target     string
	access     directoryAccess
}

func (route directoryRoute) Handle(r *web.Request, next web.Next) *web.Response {
	orgID, err := pathID(r, "organisationId")
	if err != nil {
		return fail(err)
	}

	userID := auth.User[models.User](r).ID
	run := directory.ReadSnapshot
	if route.access == directoryWrite || route.access == workWrite {
		// Hide other organisations before waiting on their write lock. Re-read
		// the membership and grants after locking for the command.
		active, err := db.Table("memberships").Where("organisation_id", "=", orgID).
			Where("user_id", "=", userID).Where("state", "=", "active").Exists(r)
		if err != nil {
			return fail(err)
		}
		if !active {
			return fail(notFound.with())
		}
	}
	if route.access != readSnapshot {
		run = db.Transaction
	}

	var response *web.Response
	err = run(r, func(ctx context.Context) error {
		switch route.access {
		case workWrite:
			if err := directory.ShareOrganisation(ctx, orgID); err != nil {
				return err
			}
		case directoryWrite:
			if err := directory.LockOrganisation(ctx, orgID); err != nil {
				return err
			}
		}
		resolved, err := route.resolve(ctx, r, orgID, userID)
		if err != nil {
			return err
		}

		response = next(r.WithContext(context.WithValue(ctx, directoryKey{}, resolved)))
		return response.Cause()
	})
	if err != nil {
		return fail(err)
	}
	return response
}

func (route directoryRoute) resolve(ctx context.Context, r *web.Request, orgID, userID int64) (directoryScope, error) {
	var resolved directoryScope
	actor, err := directory.ActiveActor(ctx, orgID, userID)
	if err != nil {
		return resolved, err
	}
	resolved.actor = actor
	switch route.target {
	case "membershipId":
		id, err := pathID(r, route.target)
		if err != nil {
			return resolved, err
		}
		if route.access == directoryWrite {
			if err := directory.LockMembership(ctx, orgID, id); err != nil {
				return resolved, err
			}
		}
		membership, err := directory.FindMembership(ctx, orgID, id)
		if err != nil {
			return resolved, err
		}
		resolved.membership = membership
		resolved.currentRole, err = directory.FindRole(ctx, orgID, membership.RoleID)
		if err != nil {
			return resolved, err
		}
	case "roleId":
		id, err := pathID(r, route.target)
		if err != nil {
			return resolved, err
		}
		resolved.currentRole, err = directory.FindRole(ctx, orgID, id)
		if err != nil {
			return resolved, err
		}
	}

	if route.permission != "" {
		if err := auth.Authorize(ctx, actor.MayUse(route.permission)); err != nil {
			return resolved, err
		}
		if err := auth.Authorize(ctx, actor.MayUse(resolved.currentRole.Permissions...)); err != nil {
			return resolved, err
		}
	}
	return resolved, nil
}

// Invitation creation preflights before parsing input. Its handler then takes
// the email lock before the organisation lock and rechecks the permission.
func invitationAccess(r *web.Request, next web.Next) *web.Response {
	orgID, err := pathID(r, "organisationId")
	if err != nil {
		return fail(err)
	}
	check := directoryRoute{permission: directory.ManageMemberships}
	err = directory.ReadSnapshot(r, func(ctx context.Context) error {
		_, err := check.resolve(ctx, r, orgID, auth.User[models.User](r).ID)
		return err
	})
	if err != nil {
		return fail(err)
	}
	return next(r)
}
