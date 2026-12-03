package httpapi

import (
	"encoding/json"
	"errors"
	"math"
	"slices"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"go.laravel.com/web"
)

var activityTypes = []string{"organisation", "membership", "role", "customer", "project", "work_order", "task", "comment", "attachment", "report"}

type activityView struct {
	recordView
	Actor      reference       `json:"actor"`
	Action     string          `json:"action"`
	Record     recordReference `json:"record"`
	OccurredAt string          `json:"occurredAt"`
	Before     json.RawMessage `json:"before"`
	After      json.RawMessage `json:"after"`
}

func listActivity(r *web.Request) *web.Response {
	page, fields, err := pageParameters(r, map[string]queryRule{
		"recordType": queryChoice(activityTypes...), "recordId": queryNumber(1, math.MaxInt64),
	})
	if err != nil {
		return fail(err)
	}
	if fields["recordId"] != "" && fields["recordType"] == "" {
		return fail(parameters.with(field("query", "recordId", "invalid_combination")))
	}
	id, _ := strconv.ParseInt(fields["recordId"], 10, 64)
	s := workScope(r)
	rows, total, err := s.Activity(r, page, fields["recordType"], id)
	if err != nil {
		return fail(err)
	}
	items := make([]activityView, 0, len(rows))
	for _, row := range rows {
		before, after := activityJSON(row.BeforeValues), activityJSON(row.AfterValues)
		if row.RecordType == "membership" && !slices.Contains(s.Grants, directory.ManageMemberships) {
			before, err = omitEmail(before)
			if err != nil {
				return fail(err)
			}
			after, err = omitEmail(after)
			if err != nil {
				return fail(err)
			}
		}
		items = append(items, activityView{record(row.Record), reference{wireID(row.ActorMembershipID), row.ActorName},
			row.Action, recordReference{row.RecordType, wireID(row.RecordID)}, instant(row.OccurredAt), before, after})
	}
	return web.JSON(pageView[activityView]{items, page.Offset, page.Limit, total})
}

func activityJSON(value *string) json.RawMessage {
	if value == nil {
		return nil
	}
	return json.RawMessage(*value)
}

func omitEmail(value json.RawMessage) (json.RawMessage, error) {
	if len(value) == 0 {
		return nil, nil
	}
	var object map[string]json.RawMessage
	if err := json.Unmarshal(value, &object); err != nil {
		return nil, err
	}
	delete(object, "email")
	return json.Marshal(object)
}

type dashboardView struct {
	AsOf                   string         `json:"asOf"`
	ActiveCustomerCount    int            `json:"activeCustomerCount"`
	ActiveProjectCount     int            `json:"activeProjectCount"`
	WorkOrderCountsByState map[string]int `json:"workOrderCountsByState"`
	TaskCountsByState      map[string]int `json:"taskCountsByState"`
	OverdueWorkOrderCount  int            `json:"overdueWorkOrderCount"`
}

func (h Handlers) dashboard(r *web.Request) *web.Response {
	now := h.BusinessNow()
	s := workScope(r)
	organisation, err := directory.Organisation(r, s.Membership.OrganisationID)
	if err != nil {
		return fail(err)
	}
	location := h.TimeZones[organisation.TimeZone]
	if location == nil {
		return fail(errors.New("stored organisation time zone is unavailable"))
	}
	view, err := s.Dashboard(r, now.In(location).Format(time.DateOnly))
	if err != nil {
		return fail(err)
	}
	return web.JSON(dashboardView{instant(now), view.ActiveCustomers, view.ActiveProjects, view.Orders, view.Tasks, view.OverdueOrders})
}
