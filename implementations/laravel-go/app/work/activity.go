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
	query := inOrganisation("activity_records", s.orgID()).WhereGroup(s.visibleActivity)
	if recordType != "" {
		query = query.WhereEq("activity_records.record_type", recordType)
	}
	if recordID != 0 {
		query = query.WhereEq("activity_records.record_id", recordID)
	}
	rows := joinParent(query, "activity_records", "memberships", "actor_membership_id").
		Join("users", "users.id", "=", "memberships.user_id").Select("activity_records.id", "activity_records.created_at", "activity_records.updated_at",
		"activity_records.actor_membership_id", "activity_records.action", "activity_records.record_type",
		"activity_records.record_id", "activity_records.occurred_at", "users.name as actor_name").
		SelectRaw("activity_records.before_values::text AS before_values, activity_records.after_values::text AS after_values")
	return readPage[ActivityRow](ctx, query, directory.Latest(rows, "activity_records.id", "activity_records.occurred_at", page))
}

func (s Scope) visibleActivity(query *db.Query) *db.Query {
	query = query.WhereIn("activity_records.record_type", []string{"organisation", "membership", "role"})
	if slices.Contains(s.Grants, SeeReports) {
		query = query.OrWhereGroup(func(q *db.Query) *db.Query {
			reports := inOrganisation("reports", s.orgID()).
				WhereEq("reports.requester_membership_id", s.Membership.ID).Select("reports.id")
			return q.WhereEq("activity_records.record_type", "report").WhereIn("activity_records.record_id", reports)
		})
	}
	if s.SeesAll() {
		return query.OrWhereGroup(func(q *db.Query) *db.Query {
			return q.WhereIn("activity_records.record_type", []string{"customer", "project", "work_order", "task", "comment", "attachment"})
		})
	}
	return query.
		OrWhereGroup(func(q *db.Query) *db.Query {
			return q.WhereEq("activity_records.record_type", "customer").
				WhereExists(s.customers().WhereColumn("customers.id", "=", "activity_records.record_id"))
		}).
		OrWhereGroup(func(q *db.Query) *db.Query {
			return q.WhereEq("activity_records.record_type", "project").
				WhereExists(s.projects().WhereColumn("projects.id", "=", "activity_records.record_id"))
		}).
		OrWhereGroup(func(q *db.Query) *db.Query {
			return q.WhereEq("activity_records.record_type", "attachment").WhereEq("activity_records.parent_type", "project").
				WhereExists(s.projects().WhereColumn("projects.id", "=", "activity_records.parent_id"))
		}).
		OrWhereGroup(func(q *db.Query) *db.Query {
			return q.WhereEq("activity_records.record_type", "work_order").
				WhereExists(s.orders().WhereColumn("work_orders.id", "=", "activity_records.record_id"))
		}).
		OrWhereGroup(func(q *db.Query) *db.Query {
			// Retained work order ancestry also covers hard-deleted tasks
			// and their contributions.
			return q.WhereIn("activity_records.record_type", []string{"task", "comment", "attachment"}).
				WhereExists(s.orders().WhereColumn("work_orders.id", "=", "activity_records.work_order_id"))
		})
}
