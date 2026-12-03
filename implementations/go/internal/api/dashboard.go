package api

import (
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

type dashboardView struct {
	AsOf            string           `json:"asOf"`
	ActiveCustomers int64            `json:"activeCustomerCount"`
	ActiveProjects  int64            `json:"activeProjectCount"`
	WorkOrderCounts map[string]int64 `json:"workOrderCountsByState"`
	TaskCounts      map[string]int64 `json:"taskCountsByState"`
	Overdue         int64            `json:"overdueWorkOrderCount"`
}

func (s *Server) dashboard(r *http.Request, sc scope) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	asOf := s.clock.BusinessNow()
	ctx := r.Context()
	today, err := sc.workDate(ctx, asOf)
	if err != nil {
		return response{}, err
	}
	counts, err := sc.queries.Dashboard(ctx, db.DashboardParams{
		OrganisationID: sc.organisationID, AllWork: sc.seesAllWork(), ActorID: sc.actor.ID, Today: today,
	})
	if err != nil {
		return response{}, err
	}
	return response{status: http.StatusOK, body: dashboardView{
		AsOf: instant(asOf), ActiveCustomers: counts.Customers, ActiveProjects: counts.Projects, Overdue: counts.Overdue,
		WorkOrderCounts: map[string]int64{"draft": counts.Draft, "approved": counts.Approved,
			"in_progress": counts.InProgress, "completed": counts.Completed, "closed": counts.Closed, "cancelled": counts.Cancelled},
		TaskCounts: map[string]int64{"to_do": counts.ToDo, "in_progress": counts.TasksInProgress,
			"blocked": counts.Blocked, "done": counts.Done, "cancelled": counts.TasksCancelled},
	}}, nil
}
