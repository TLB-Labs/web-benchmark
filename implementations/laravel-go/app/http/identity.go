package httpapi

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/auth"
	"go.laravel.com/db"
	"go.laravel.com/hash"
	"go.laravel.com/model"
	"go.laravel.com/web"
)

func tokenDigest(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

func bearerUser(r *web.Request) (*models.User, error) {
	if len(r.Header.Values("Authorization")) != 1 {
		return nil, nil
	}
	token := r.BearerToken()
	if len(token) != base64.RawURLEncoding.EncodedLen(32) {
		return nil, nil
	}
	decoded, err := base64.RawURLEncoding.Strict().DecodeString(token)
	if err != nil || len(decoded) != 32 || base64.RawURLEncoding.EncodeToString(decoded) != token {
		return nil, nil
	}
	user, err := db.Table("tokens").Join("users", "users.id", "=", "tokens.user_id").
		Select("users.id", "users.name", "users.email", "users.created_at", "users.updated_at").
		Where("tokens.digest", "=", tokenDigest(token)).Where("tokens.expires_at", ">", time.Now().UTC()).
		First[models.User](r)
	return auth.Found(&user, err)
}

func (h Handlers) register(r *web.Request) *web.Response {
	input := jsonBody(r)
	name, email, password := input.name("name", true, 120), input.email(), input.password()
	var settings *directory.OrganisationSettings
	if org := input.nested("organisation"); org != nil {
		orgName := org.name("name", true, 120)
		currency := org.choice("currency", true, "EUR", "GBP", "JPY", "KWD", "USD")
		zone := org.timeZone(h.TimeZones, true)
		if err := org.finish(); err != nil {
			input.fields = append(input.fields, org.fields...)
		} else {
			settings = &directory.OrganisationSettings{Name: *orgName, Currency: *currency, TimeZone: *zone}
		}
	}
	if err := input.finish(); err != nil {
		return fail(err)
	}
	passwordHash, err := hash.Make(r, *password)
	if err != nil {
		return fail(err)
	}
	user, err := directory.Register(r, *name, *email, passwordHash, settings)
	if err != nil {
		return fail(err)
	}
	return web.Created(struct {
		User userView `json:"user"`
	}{userRepresentation(user)})
}

func createSession(r *web.Request) *web.Response {
	input := jsonBody(r)
	email, password := input.email(), input.password()
	if err := input.finish(); err != nil {
		return fail(err)
	}
	user, err := directory.UserByEmail(r, *email)
	if err != nil {
		if _, missing := errors.AsType[*db.NotFoundError](err); !missing {
			return fail(err)
		}
	}
	if !hash.From(r).CheckLogin(*password, user.PasswordHash) {
		return fail(badCredentials.with())
	}

	var secret [32]byte
	rand.Read(secret[:])
	token := base64.RawURLEncoding.EncodeToString(secret[:])
	now := time.Now().UTC().Truncate(time.Microsecond)
	stored := models.Token{
		Record: models.Record{CreatedAt: now, UpdatedAt: now}, UserID: user.ID,
		Digest: tokenDigest(token), IssuedAt: now, ExpiresAt: now.Add(24 * time.Hour),
	}
	if err := model.Create(r, &stored); err != nil {
		return fail(err)
	}
	return web.JSON(struct {
		AccessToken string `json:"accessToken"`
		TokenType   string `json:"tokenType"`
		ExpiresAt   string `json:"expiresAt"`
	}{token, "Bearer", instant(stored.ExpiresAt)})
}

func deleteSession(r *web.Request) *web.Response {
	user := auth.User[models.User](r)
	_, err := db.Table("tokens").Where("user_id", "=", user.ID).
		Where("digest", "=", tokenDigest(r.BearerToken())).Delete(r)
	if err != nil {
		return fail(err)
	}
	return web.NoContent()
}

func getMe(r *web.Request) *web.Response {
	return web.JSON(userRepresentation(*auth.User[models.User](r)))
}

func listMyMemberships(r *web.Request) *web.Response {
	page, err := pagination(r, true)
	if err != nil {
		return fail(err)
	}
	var body pageView[myMembershipView]
	err = directory.ReadSnapshot(r, func(ctx context.Context) error {
		rows, total, err := directory.ListMyMemberships(ctx, auth.User[models.User](r).ID, page)
		if err != nil {
			return err
		}
		items := make([]myMembershipView, 0, len(rows))
		for _, row := range rows {
			var grants []string
			if err := json.Unmarshal([]byte(row.GrantsJSON), &grants); err != nil {
				return err
			}
			items = append(items, myMembershipView{
				membershipRepresentation(row.Membership, false),
				reference{wireID(row.OrganisationID), row.OrganisationName}, grants,
			})
		}
		body = pageView[myMembershipView]{items, page.Offset, page.Limit, total}
		return nil
	})
	if err != nil {
		return fail(err)
	}
	return web.JSON(body)
}
