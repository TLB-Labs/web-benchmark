package api

import (
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

type dashboardView struct {
	AsOf            string           `json:"asOf"`
	ActiveCustomers int64            `json:"activeCustomerCount"`
	ActiveProjects  int64            `json:"activeProjectCount"`
	WorkOrderCounts map[string]int64 `json:"workOrderCountsByState"`
	TaskCounts      map[string]int64 `json:"taskCountsByState"`
	Overdue         int64            `json:"overdueWorkOrderCount"`
}

func (s *server) dashboard(c *gin.Context, org *organisationScope) (result, error) {
	if _, err := validateQuery(c, nil); err != nil {
		return result{}, err
	}
	asOf := s.clock.Observe()
	ctx := c.Request.Context()
	today, err := org.workDate(ctx, asOf)
	if err != nil {
		return result{}, err
	}
	counts, err := org.queries.Dashboard(ctx, db.DashboardParams{
		OrganisationID: org.id, AllWork: org.seesAllWork(), ActorID: org.actor.ID, Today: today,
	})
	if err != nil {
		return result{}, err
	}
	return result{status: http.StatusOK, value: dashboardView{
		AsOf: instant(asOf), ActiveCustomers: counts.Customers, ActiveProjects: counts.Projects, Overdue: counts.Overdue,
		WorkOrderCounts: map[string]int64{"draft": counts.Draft, "approved": counts.Approved,
			"in_progress": counts.InProgress, "completed": counts.Completed, "closed": counts.Closed, "cancelled": counts.Cancelled},
		TaskCounts: map[string]int64{"to_do": counts.ToDo, "in_progress": counts.TasksInProgress,
			"blocked": counts.Blocked, "done": counts.Done, "cancelled": counts.TasksCancelled},
	}}, nil
}
