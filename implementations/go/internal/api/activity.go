package api

import (
	"encoding/json"
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

type activityView struct {
	record
	Actor      reference       `json:"actor"`
	Action     string          `json:"action"`
	Record     typedReference  `json:"record"`
	OccurredAt string          `json:"occurredAt"`
	Before     json.RawMessage `json:"before"`
	After      json.RawMessage `json:"after"`
}

func (s *Server) listActivity(r *http.Request, sc scope) (response, error) {
	if err := sc.require("see_activity_log"); err != nil {
		return response{}, err
	}
	allowed := pagingFields()
	allowed["recordType"] = queryEnum("organisation", "membership", "role", "customer", "project",
		"work_order", "task", "comment", "attachment", "report")
	allowed["recordId"] = queryID
	values, err := query(r, allowed)
	if err != nil {
		return response{}, err
	}
	if values["recordId"] != "" && values["recordType"] == "" {
		return response{}, parameters.with(field("query", "recordId", "invalid_combination"))
	}
	p := pageParameters(values)
	ctx := r.Context()
	selected, err := sc.queries.FindActivityPage(ctx, db.FindActivityPageParams{
		OrganisationID: sc.organisationID, ActorID: sc.actor.ID, AllWork: sc.seesAllWork(), SeeReports: sc.has("see_reports"),
		RecordType: optionalText(values["recordType"]), RecordID: optionalID(values["recordId"]), PageOffset: p.offset, PageLimit: p.limit,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]activityView, 0, len(selected.PageIds))
	if len(selected.PageIds) > 0 {
		rows, err := sc.queries.GetActivityPage(ctx, db.GetActivityPageParams{OrganisationID: sc.organisationID, PageIds: selected.PageIds})
		if err != nil {
			return response{}, err
		}
		for _, row := range rows {
			a := row.ActivityRecord
			before, after := json.RawMessage(a.BeforeValues), json.RawMessage(a.AfterValues)
			if a.RecordType == "membership" && !sc.has("manage_memberships") {
				before, err = redactMembershipEmail(before)
				if err != nil {
					return response{}, err
				}
				after, err = redactMembershipEmail(after)
				if err != nil {
					return response{}, err
				}
			}
			items = append(items, activityView{
				recordFields(a.ID, a.CreatedAt, a.UpdatedAt), reference{publicID(a.ActorMembershipID), row.ActorName},
				a.Action, typedReference{a.RecordType, publicID(a.RecordID)}, instant(a.OccurredAt), before, after,
			})
		}
	}
	return response{status: http.StatusOK, body: page[activityView]{items, p.offset, p.limit, selected.Total}}, nil
}

func redactMembershipEmail(raw json.RawMessage) (json.RawMessage, error) {
	if raw == nil {
		return nil, nil
	}
	var values map[string]json.RawMessage
	if err := json.Unmarshal(raw, &values); err != nil {
		return nil, err
	}
	delete(values, "email")
	return json.Marshal(values)
}
