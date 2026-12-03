package api

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
	"golang.org/x/crypto/bcrypt"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

const passwordCost = 12

func hashPassword(password string) (string, error) {
	hash, err := bcrypt.GenerateFromPassword([]byte(password), passwordCost)
	if err != nil {
		return "", err
	}
	// x/crypto emits 2a. Its computation already implements the corrected
	// algorithm for this validated input; the contract uses the portable 2b prefix.
	hash[2] = 'b'
	return string(hash), nil
}

func (s *Server) acquirePasswordSlot(ctx context.Context) error {
	select {
	case s.passwordSlots <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (s *Server) register(r *http.Request) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	userName := body.string("name", true, name(120))
	address := body.string("email", true, email)
	secret := body.string("password", true, password)
	var settings db.CreateOrganisationParams
	org := body.object("organisation")
	if org != nil {
		orgName := org.string("name", true, name(120))
		currency := org.string("currency", true, enum("EUR", "GBP", "JPY", "KWD", "USD"))
		zone := org.string("timeZone", true, s.timeZone)
		nestedErrors := org.collect()
		if len(nestedErrors) == 0 {
			settings.Name, settings.Currency, settings.TimeZone = *orgName, *currency, *zone
		}
		body.fields = append(body.fields, nestedErrors...)
	}
	if err := body.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()

	// Take bcrypt capacity before a database connection. Sign-in releases
	// its connection before verification and its bcrypt slot before writing.
	if err := s.acquirePasswordSlot(ctx); err != nil {
		return response{}, err
	}
	defer func() { <-s.passwordSlots }()

	return s.transaction(ctx, pgx.TxOptions{}, func(q *db.Queries) (response, error) {
		if err := q.LockEmail(ctx, *address); err != nil {
			return response{}, err
		}
		if _, err := q.FindUserByEmail(ctx, *address); !errors.Is(err, pgx.ErrNoRows) {
			if err == nil {
				err = duplicateEmail.with()
			}
			return response{}, err
		}
		invitations, err := q.ListInvitations(ctx, address)
		if err != nil {
			return response{}, err
		}
		switch {
		case len(invitations) == 0 && org == nil:
			return response{}, validation.with(field("body", "/organisation", "required"))
		case len(invitations) != 0 && org != nil:
			return response{}, validation.with(field("body", "/organisation", "invalid_combination"))
		}
		hash, err := hashPassword(*secret)
		if err != nil {
			return response{}, err
		}
		// Lock every destination in ascending organisation ID order. The
		// email lock prevents new invitations for this address in the meantime.
		for _, invitation := range invitations {
			if _, err := q.LockOrganisation(ctx, invitation.OrganisationID); err != nil {
				return response{}, err
			}
		}
		at := s.clock.now()
		user, err := q.CreateUser(ctx, db.CreateUserParams{Name: *userName, Email: *address, PasswordHash: hash, CommandTime: at})
		if err != nil {
			return response{}, uniqueConflict(err, "users_email_key", duplicateEmail)
		}
		if org != nil {
			settings.CommandTime = at
			err = registerFounder(ctx, q, settings, db.GetUserRow(user))
		} else {
			err = activateInvitations(ctx, q, invitations, db.GetUserRow(user), at)
		}
		if err != nil {
			return response{}, err
		}
		return response{status: 201, body: struct {
			User userView `json:"user"`
		}{representUser(db.GetUserRow(user))}}, nil
	})
}

var permissionCatalogue = []string{
	"update_organisation", "manage_memberships", "manage_roles", "manage_customers", "manage_projects",
	"see_all_work", "manage_work_orders", "approve_work_orders", "sign_off_work_orders", "own_work_orders",
	"be_assigned_tasks", "contribute", "see_activity_log", "see_reports",
}

var startingRoles = []struct {
	name   string
	grants []string
}{
	{"Administrator", permissionCatalogue},
	{"Manager", permissionCatalogue[3:]},
	{"Technician", []string{"be_assigned_tasks", "contribute"}},
	{"Viewer", []string{"see_all_work", "see_reports"}},
}

func registerFounder(ctx context.Context, q *db.Queries, settings db.CreateOrganisationParams, user db.GetUserRow) error {
	org, err := q.CreateOrganisation(ctx, settings)
	if err != nil {
		return err
	}
	at := settings.CommandTime
	if err := q.CreateWorkOrderCounter(ctx, db.CreateWorkOrderCounterParams{OrganisationID: org.ID, CommandTime: at}); err != nil {
		return err
	}

	var roles []db.Role
	for _, starter := range startingRoles {
		role, err := insertRole(ctx, q, org.ID, starter.name, starter.grants, starter.name == "Administrator", at)
		if err != nil {
			return err
		}
		roles = append(roles, role)
	}
	member, err := insertMembership(ctx, q, db.CreateMembershipParams{
		OrganisationID: org.ID, RoleID: roles[0].ID, UserID: &user.ID, State: "active", CommandTime: at,
	})
	if err != nil {
		return err
	}
	activity := activityWriter{q, org.ID, member.ID, at}
	if err := activity.record(ctx, "organisation", org.ID, "created", nil, organisationValues(org)); err != nil {
		return err
	}
	for i, role := range roles {
		if err := activity.record(ctx, "role", role.ID, "created", nil, roleValues(role, startingRoles[i].grants)); err != nil {
			return err
		}
	}
	return activity.record(ctx, "membership", member.ID, "created", nil, membershipValues(member, &user.Name, user.Email))
}

func activateInvitations(ctx context.Context, q *db.Queries, invitations []db.Membership, user db.GetUserRow, at time.Time) error {
	for _, invitation := range invitations {
		// An invitation's role may have changed before the organisation lock.
		current, err := q.GetMembership(ctx, db.GetMembershipParams{OrganisationID: invitation.OrganisationID, ID: invitation.ID})
		if err != nil {
			return err
		}
		member, err := q.ActivateInvitation(ctx, db.ActivateInvitationParams{
			OrganisationID: invitation.OrganisationID, ID: invitation.ID, UserID: &user.ID, UpdatedAt: at,
		})
		if err != nil {
			return err
		}
		activity := activityWriter{q, member.OrganisationID, member.ID, at}
		if err := activity.record(ctx, "membership", member.ID, "activated",
			membershipValues(current.Membership, nil, current.Email), membershipValues(member, &user.Name, user.Email)); err != nil {
			return err
		}
	}
	return nil
}

func (s *Server) createSession(r *http.Request) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	address := body.string("email", true, email)
	secret := body.string("password", true, password)
	if err := body.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	user, err := s.queries.FindCredentials(ctx, *address)
	unknown := errors.Is(err, pgx.ErrNoRows)
	if err != nil && !unknown {
		return response{}, err
	}
	hash := []byte(user.PasswordHash)
	if unknown {
		hash = s.dummyHash
	}
	if err := s.acquirePasswordSlot(ctx); err != nil {
		return response{}, err
	}
	match := bcrypt.CompareHashAndPassword(hash, []byte(*secret))
	<-s.passwordSlots
	if unknown || errors.Is(match, bcrypt.ErrMismatchedHashAndPassword) {
		return response{}, credentials.with()
	}
	if match != nil {
		return response{}, match
	}

	var raw [32]byte
	rand.Read(raw[:])
	token := base64.RawURLEncoding.EncodeToString(raw[:])
	issuedAt := s.clock.now()
	expiresAt := issuedAt.Add(24 * time.Hour)
	if err := s.queries.CreateToken(ctx, db.CreateTokenParams{
		UserID: user.ID, Digest: tokenDigest(token), IssuedAt: issuedAt, ExpiresAt: expiresAt,
	}); err != nil {
		return response{}, err
	}
	return response{status: 200, body: struct {
		AccessToken string `json:"accessToken"`
		TokenType   string `json:"tokenType"`
		ExpiresAt   string `json:"expiresAt"`
	}{token, "Bearer", instant(expiresAt)}}, nil
}

func (s *Server) deleteSession(r *http.Request, id identity) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	err := s.queries.DeleteToken(r.Context(), db.DeleteTokenParams{Digest: id.digest, UserID: id.userID})
	return response{status: 204}, err
}

func (s *Server) getMe(r *http.Request, id identity) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	user, err := s.queries.GetUser(r.Context(), id.userID)
	return response{status: 200, body: representUser(user)}, err
}

func (s *Server) listMyMemberships(r *http.Request, id identity) (response, error) {
	paging, err := readPaging(r, true)
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	return s.transaction(ctx, readSnapshot, func(q *db.Queries) (response, error) {
		rows, err := q.ListMyMemberships(ctx, db.ListMyMembershipsParams{
			UserID: &id.userID, StateFilter: paging.state, PageLimit: paging.limit, PageOffset: paging.offset,
		})
		if err != nil {
			return response{}, err
		}
		total, err := q.CountMyMemberships(ctx, db.CountMyMembershipsParams{UserID: &id.userID, StateFilter: paging.state})
		if err != nil {
			return response{}, err
		}
		items := make([]myMembershipView, 0, len(rows))
		for _, row := range rows {
			items = append(items, myMembershipView{
				representMembership(row.Membership, row.RoleName, &row.UserName, nil),
				reference{publicID(row.Membership.OrganisationID), row.OrganisationName}, row.Permissions,
			})
		}
		return response{status: 200, body: page[myMembershipView]{items, paging.offset, paging.limit, total}}, nil
	})
}
