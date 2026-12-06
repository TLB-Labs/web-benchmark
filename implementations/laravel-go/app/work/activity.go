package work

import (
	"context"
	"slices"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
)

const SeeReports = "see_reports"

type ActivityRow struct {
	models.ActivityRecord
	ActorName string
}

func (s Scope) Activity(ctx context.Context, page directory.Page, recordType string, recordID int64) ([]ActivityRow, int, error) {
	query := inOrganisation("activity_records", s.orgID())
	if recordType != "" {
		query = query.WhereEq("activity_records.record_type", recordType)
	}
	if recordID != 0 {
		query = query.WhereEq("activity_records.record_id", recordID)
	}
	branches := s.activityVisibility()
	total := 0
	for _, visible := range branches {
		count, err := visible(query).Count(ctx)
		if err != nil {
			return nil, 0, err
		}
		total += count
	}
	matching := query.WhereGroup(func(q *db.Query) *db.Query {
		q = branches[0](q)
		for _, visible := range branches[1:] {
			q = q.OrWhereGroup(visible)
		}
		return q
	})
	rows := joinParent(matching, "activity_records", "memberships", "actor_membership_id").
		Join("users", "users.id", "=", "memberships.user_id").Select("activity_records.id", "activity_records.created_at", "activity_records.updated_at",
		"activity_records.actor_membership_id", "activity_records.action", "activity_records.record_type",
		"activity_records.record_id", "activity_records.occurred_at", "users.name as actor_name").
		SelectRaw("activity_records.before_values::text AS before_values, activity_records.after_values::text AS after_values")
	items, err := directory.Latest(rows, "activity_records.id", "activity_records.occurred_at", page).Get[ActivityRow](ctx)
	return items, total, err
}

func (s Scope) activityVisibility() []func(*db.Query) *db.Query {
	var branches []func(*db.Query) *db.Query
	if s.SeesAll() {
		branches = []func(*db.Query) *db.Query{
			func(q *db.Query) *db.Query {
				return q.WhereRaw("activity_records.record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')")
			},
		}
	} else {
		orders := s.orders()
		projects := s.projects().Select("projects.id")
		branches = []func(*db.Query) *db.Query{
			func(q *db.Query) *db.Query {
				return q.WhereIn("activity_records.record_type", []string{"organisation", "membership", "role"})
			},
			func(q *db.Query) *db.Query {
				return q.WhereEq("activity_records.record_type", "customer").
					WhereIn("activity_records.record_id", s.customers().Select("customers.id"))
			},
			func(q *db.Query) *db.Query {
				return q.WhereEq("activity_records.record_type", "project").WhereIn("activity_records.record_id", projects)
			},
			func(q *db.Query) *db.Query {
				return q.WhereEq("activity_records.record_type", "work_order").
					WhereIn("activity_records.record_id", orders.Select("work_orders.id"))
			},
			func(q *db.Query) *db.Query {
				return q.WhereRaw("activity_records.record_type = 'attachment' AND activity_records.parent_type = 'project'").
					WhereIn("activity_records.parent_id", projects)
			},
			func(q *db.Query) *db.Query {
				// Keep the work-order ancestry for deleted tasks and their contributions.
				return q.WhereRaw("activity_records.record_type IN ('task', 'comment', 'attachment')").
					WhereNotNull("activity_records.work_order_id").
					WhereRaw("activity_records.parent_type IS DISTINCT FROM 'project'").
					WhereIn("activity_records.work_order_id", orders.Select("work_orders.id"))
			},
		}
	}
	if slices.Contains(s.Grants, SeeReports) {
		reports := inOrganisation("reports", s.orgID()).
			WhereEq("reports.requester_membership_id", s.Membership.ID).Select("reports.id")
		branches = append(branches, func(q *db.Query) *db.Query {
			return q.WhereEq("activity_records.record_type", "report").WhereIn("activity_records.record_id", reports)
		})
	}
	return branches
}
