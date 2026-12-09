package work

import (
	"context"
	"errors"
	"slices"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

var (
	ErrAssignment = errors.New("assignment_ineligible")
	ErrBudget     = errors.New("budget_exceeded")
	ErrOverlap    = errors.New("schedule_overlap")
)

// Command runs inside the write transaction after authorisation under the
// shared organisation lock.
type Command struct {
	Scope
	now time.Time
}

func (s Scope) NewCommand() Command {
	return Command{s, time.Now().UTC().Truncate(time.Microsecond)}
}

func (c Command) created() models.Versioned {
	return models.Versioned{Record: models.Record{CreatedAt: c.now, UpdatedAt: c.now}}
}

func (c Command) advance(ctx context.Context, table string, row models.Versioned, fields db.Values) error {
	fields["version"] = row.Version + 1
	fields["updated_at"] = c.now
	_, err := inOrganisation(table, c.orgID()).WhereEq("id", row.ID).Update(ctx, fields)
	return err
}

func (c Command) activity(ctx context.Context, change directory.Activity) error {
	return directory.WriteActivity(ctx, c.Membership.ID, c.orgID(), c.now, change)
}

func checkVersion(row models.Versioned, version int32) error {
	if row.Version != version {
		return directory.ErrStaleVersion
	}
	return nil
}

func (s Scope) lockProject(ctx context.Context, projectID int64) (models.Project, error) {
	return db.SelectOne[models.Project](ctx, `
		SELECT * FROM projects WHERE organisation_id = ? AND id = ? FOR NO KEY UPDATE`, s.orgID(), projectID)
}

func (c Command) lockActiveProject(ctx context.Context, id int64) (models.Project, error) {
	project, err := c.lockProject(ctx, id)
	if err != nil {
		return project, err
	}
	customer, err := c.customer(ctx, project.CustomerID)
	if err != nil {
		return project, err
	}
	if project.State == "archived" || customer.State == "archived" {
		return project, directory.ErrLifecycle
	}
	return project, nil
}

func (c Command) customer(ctx context.Context, id int64) (models.Customer, error) {
	return inOrganisation("customers", c.orgID()).WhereEq("id", id).First[models.Customer](ctx)
}

func (c Command) membership(ctx context.Context, id int64) (models.Membership, error) {
	return model.Query[models.Membership]().WhereEq("organisation_id", c.orgID()).WhereEq("id", id).First(ctx)
}

func (c Command) lockMemberships(ctx context.Context, ids ...*int64) error {
	keys := make([]int64, 0, len(ids))
	for _, id := range ids {
		if id != nil {
			keys = append(keys, *id)
		}
	}
	if len(keys) == 0 {
		return nil
	}
	// A single array binding accommodates a cascade of any legal size.
	_, err := db.Select[int64](ctx, `
		SELECT id FROM memberships WHERE organisation_id = ? AND id = ANY(CAST(? AS bigint[]))
		ORDER BY id FOR NO KEY UPDATE`, c.orgID(), keys)
	return err
}

func (c Command) requireEligibility(ctx context.Context, id int64, permission string) error {
	member, err := c.membership(ctx, id)
	if err != nil {
		return err
	}
	if member.State != "active" {
		return ErrAssignment
	}
	grants, err := directory.Grants(ctx, c.orgID(), member.RoleID)
	if err != nil {
		return err
	}
	if !slices.Contains(grants, permission) {
		return ErrAssignment
	}
	return nil
}

func optionalID(id *int64) *string {
	if id == nil {
		return nil
	}
	value := strconv.FormatInt(*id, 10)
	return &value
}

func date(value *time.Time) *string {
	if value == nil {
		return nil
	}
	text := value.Format(time.DateOnly)
	return &text
}

func timestamp(value *time.Time) *string {
	if value == nil {
		return nil
	}
	text := value.UTC().Format("2006-01-02T15:04:05.000Z")
	return &text
}
