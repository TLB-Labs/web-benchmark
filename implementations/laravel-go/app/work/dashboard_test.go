package work

import (
	"strings"
	"testing"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/db/postgres"
)

func TestRestrictedReadsUseSetBasedAssignmentVisibility(t *testing.T) {
	// ToSQL uses the PostgreSQL dialect without connecting to a server.
	conn, err := db.Open(db.Config{URL: "postgres://localhost/dashboard"}, postgres.Driver)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	ctx := conn.Context(t.Context())
	scope := Scope{Actor: directory.Actor{Membership: models.Membership{ID: 2, OrganisationID: 1}}}
	customers, projects, orders, tasks := scope.dashboardQueries()

	for _, test := range []struct {
		name  string
		query *db.Query
	}{
		{"dashboard customers", customers},
		{"dashboard projects", projects},
		{"dashboard orders", orders},
		{"dashboard tasks", tasks},
		{"customer list", scope.customers()},
		{"project list", scope.projects()},
		{"work order list", scope.orders()},
	} {
		t.Run(test.name, func(t *testing.T) {
			sql, _, err := test.query.ToSQL(ctx)
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(sql, `"tasks"."work_order_id" = "work_orders"."id"`) {
				t.Errorf("assignment lookup is correlated to each work order: %s", sql)
			}
			if !strings.Contains(sql, `"tasks"."assignee_membership_id" =`) ||
				!strings.Contains(sql, `"work_orders"."owner_membership_id" =`) {
				t.Errorf("query must include both assigned tasks and owned work orders: %s", sql)
			}
		})
	}
}
