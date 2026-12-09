package directory

import (
	"context"
	"errors"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

var (
	ErrDuplicateEmail      = errors.New("duplicate_email")
	ErrDuplicateName       = errors.New("duplicate_name")
	ErrDuplicateMembership = errors.New("duplicate_membership")
	ErrLastAdministrator   = errors.New("last_administrator")
	ErrStaleVersion        = errors.New("stale_version")
	ErrLifecycle           = errors.New("lifecycle_conflict")
	ErrOrganisationNeeded  = errors.New("organisation_required")
	ErrOrganisationInvited = errors.New("organisation_with_invitation")
)

func UserByEmail(ctx context.Context, email string) (models.User, error) {
	return model.Query[models.User]().WhereRaw(`lower(btrim(email) COLLATE "C") = ?`, email).First(ctx)
}

func Organisation(ctx context.Context, id int64) (models.Organisation, error) {
	return model.Query[models.Organisation]().Where("id", "=", id).First(ctx)
}

func LockOrganisation(ctx context.Context, id int64) error {
	_, err := model.Query[models.Organisation]().Where("id", "=", id).LockForUpdate().First(ctx)
	return err
}

func ShareOrganisation(ctx context.Context, id int64) error {
	_, err := db.Table("organisations").WhereEq("id", id).Select("id").SharedLock().First[int64](ctx)
	return err
}

// Invitation and registration take the email lock before any organisation
// lock. Hash collisions only serialise otherwise independent addresses.
func LockEmail(ctx context.Context, email string) error {
	_, err := db.Exec(ctx, "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", email)
	return err
}

func ActiveActor(ctx context.Context, organisationID, userID int64) (Actor, error) {
	membership, err := model.Query[models.Membership]().
		Where("organisation_id", "=", organisationID).
		Where("user_id", "=", userID).
		Where("state", "=", "active").First(ctx)
	if err != nil {
		return Actor{}, err
	}
	grants, err := Grants(ctx, organisationID, membership.RoleID)
	return Actor{Membership: membership, Grants: grants}, err
}

// ReadSnapshot uses the framework transaction and sets PostgreSQL transaction
// characteristics before any statement reads a snapshot.
func ReadSnapshot(ctx context.Context, read func(context.Context) error) error {
	return db.Transaction(ctx, func(ctx context.Context) error {
		if _, err := db.Exec(ctx, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"); err != nil {
			return err
		}
		return read(ctx)
	})
}

type Page struct {
	Offset int
	Limit  int
	State  string
}

func Latest(query *db.Query, id, timeColumn string, page Page) *db.Query {
	// Column names come from the calling query, always as static identifiers.
	return query.OrderByDesc(timeColumn).OrderByRaw(id + `::text COLLATE "C"`).Offset(page.Offset).Limit(page.Limit)
}

func commandTime() time.Time { return time.Now().UTC().Truncate(time.Microsecond) }
