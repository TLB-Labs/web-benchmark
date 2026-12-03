package api

import (
	"context"
	"errors"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/identity"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
)

func (s *server) createSession(c *gin.Context) (result, error) {
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var address, secret *string
	if err := bindJSON(c, func(body *object) {
		address = body.text("email", true, email)
		secret = body.text("password", true, password)
	}); err != nil {
		return result{}, err
	}

	session, err := s.identity.SignIn(c.Request.Context(), *address, *secret)
	if errors.Is(err, identity.ErrCredentials) {
		return result{}, invalidCredentials.error()
	}
	if err != nil {
		return result{}, err
	}
	return ok(struct {
		AccessToken string `json:"accessToken"`
		TokenType   string `json:"tokenType"`
		ExpiresAt   string `json:"expiresAt"`
	}{session.Token, "Bearer", instant(session.ExpiresAt)}), nil
}

func (s *server) deleteSession(c *gin.Context) (result, error) {
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	return result{status: 204}, s.identity.SignOut(c.Request.Context(), principal(c))
}

func (s *server) getMe(c *gin.Context) (result, error) {
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	user, err := s.queries.UserByID(c.Request.Context(), principal(c).UserID)
	return ok(userView(user)), err
}

func (s *server) listMyMemberships(c *gin.Context) (result, error) {
	paging, state, err := pageQuery(c, true)
	if err != nil {
		return result{}, err
	}
	ctx, userID := c.Request.Context(), principal(c).UserID
	return s.transaction(ctx, readSnapshot, func(_ pgx.Tx, q *db.Queries) (result, error) {
		rows, err := q.ListUserMemberships(ctx, db.ListUserMembershipsParams{
			UserID: &userID, StateFilter: state, PageLimit: paging.Limit, PageOffset: paging.Offset,
		})
		if err != nil {
			return result{}, err
		}
		count, err := q.UserMembershipCount(ctx, db.UserMembershipCountParams{UserID: &userID, StateFilter: state})
		if err != nil {
			return result{}, err
		}
		items := make([]myMembershipResource, 0, len(rows))
		for _, row := range rows {
			items = append(items, myMembershipResource{
				membershipResource: membershipView(row.Membership, row.RoleName, &row.UserName, nil),
				Organisation:       reference{decimalID(row.Membership.OrganisationID), row.OrganisationName},
				Permissions:        row.Grants,
			})
		}
		return ok(page[myMembershipResource]{paging, items, count}), nil
	})
}

type registration struct {
	name, email, password *string
	organisation          *db.InsertOrganisationParams
}

func (s *server) register(c *gin.Context) (result, error) {
	if err := noQuery(c); err != nil {
		return result{}, err
	}
	var input registration
	if err := bindJSON(c, func(body *object) {
		input.name = body.text("name", true, name)
		input.email = body.text("email", true, email)
		input.password = body.text("password", true, password)
		body.nested("organisation", func(settings *object) {
			title := settings.text("name", true, name)
			currency := settings.text("currency", true, oneOf("EUR", "GBP", "JPY", "KWD", "USD"))
			zone := settings.text("timeZone", true, s.timeZone)
			if title != nil && currency != nil && zone != nil {
				input.organisation = &db.InsertOrganisationParams{Name: *title, Currency: *currency, TimeZone: *zone}
			}
		})
	}); err != nil {
		return result{}, err
	}

	ctx := c.Request.Context()
	// Complete CPU-bound work before taking a pool connection or a lock.
	hash, err := s.identity.HashPassword(ctx, *input.password)
	if err != nil {
		return result{}, err
	}
	return s.transaction(ctx, pgx.TxOptions{}, func(_ pgx.Tx, q *db.Queries) (result, error) {
		return registerUser(ctx, q, input, hash)
	})
}

func registerUser(ctx context.Context, q *db.Queries, input registration, hash string) (result, error) {
	if err := q.LockInvitationAddress(ctx, *input.email); err != nil {
		return result{}, err
	}
	_, err := q.UserByEmail(ctx, *input.email)
	switch {
	case err == nil:
		return result{}, duplicateEmail.error()
	case !errors.Is(err, pgx.ErrNoRows):
		return result{}, err
	}
	invited, err := q.PendingInvitations(ctx, input.email)
	if err != nil {
		return result{}, err
	}
	switch {
	case len(invited) == 0 && input.organisation == nil:
		return result{}, invalidBody.error(issue("body", "/organisation", "required"))
	case len(invited) > 0 && input.organisation != nil:
		return result{}, invalidBody.error(issue("body", "/organisation", "invalid_combination"))
	}

	// PendingInvitations orders by organisation ID, giving concurrent
	// registrations with overlapping invitations the same lock order.
	for _, invite := range invited {
		if _, err := q.LockOrganisation(ctx, invite.OrganisationID); err != nil {
			return result{}, err
		}
	}
	at := commandTime()
	user, err := q.InsertUser(ctx, db.InsertUserParams{Name: *input.name, Email: *input.email, PasswordHash: hash, At: at})
	if err != nil {
		return result{}, uniqueViolation(err, duplicateEmail, "users_email_key")
	}

	if input.organisation != nil {
		input.organisation.At = at
		if err := foundOrganisation(ctx, q, *input.organisation, user); err != nil {
			return result{}, err
		}
	}
	for _, invite := range invited {
		key := db.MembershipByIDParams{OrganisationID: invite.OrganisationID, ID: invite.ID}
		before, err := q.MembershipByID(ctx, key)
		if err != nil {
			return result{}, err
		}
		after, err := q.AcceptInvitation(ctx, db.AcceptInvitationParams{
			OrganisationID: invite.OrganisationID, ID: invite.ID, UserID: &user.ID, UpdatedAt: at,
		})
		if err != nil {
			return result{}, err
		}
		activity := activityWriter{q, invite.OrganisationID, invite.ID, at}
		if err := activity.record(ctx, "membership", invite.ID, "activated",
			membershipValues(before.Membership, nil, before.Email), membershipValues(after, &user.Name, user.Email)); err != nil {
			return result{}, err
		}
	}
	payload := struct {
		User userResource `json:"user"`
	}{userView(db.UserByIDRow(user))}
	return result{status: 201, value: payload}, nil
}
