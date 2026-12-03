package api

import (
	"encoding/json"
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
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

func (s *server) listActivity(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("see_activity_log"); err != nil {
		return result{}, err
	}
	allowed := paginationRules()
	allowed["recordType"] = queryEnum("organisation", "membership", "role", "customer", "project",
		"work_order", "task", "comment", "attachment", "report")
	allowed["recordId"] = queryID
	queryValues, err := validateQuery(c, allowed)
	if err != nil {
		return result{}, err
	}
	if queryValues.Get("recordId") != "" && queryValues.Get("recordType") == "" {
		return result{}, parameters.error(issue("query", "recordId", "invalid_combination"))
	}
	p := readPagination(queryValues)
	ctx := c.Request.Context()
	selected, err := org.queries.FindActivityPage(ctx, db.FindActivityPageParams{
		OrganisationID: org.id, ActorID: org.actor.ID, AllWork: org.seesAllWork(), SeeReports: org.has("see_reports"),
		RecordType: optionalText(queryValues.Get("recordType")), RecordID: optionalID(queryValues.Get("recordId")), PageOffset: p.Offset, PageLimit: p.Limit,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]activityView, 0, len(selected.PageIds))
	if len(selected.PageIds) > 0 {
		rows, err := org.queries.GetActivityPage(ctx, db.GetActivityPageParams{OrganisationID: org.id, PageIds: selected.PageIds})
		if err != nil {
			return result{}, err
		}
		for _, row := range rows {
			a := row.ActivityRecord
			before, after := json.RawMessage(a.BeforeValues), json.RawMessage(a.AfterValues)
			if a.RecordType == "membership" && !org.has("manage_memberships") {
				before, err = redactMembershipEmail(before)
				if err != nil {
					return result{}, err
				}
				after, err = redactMembershipEmail(after)
				if err != nil {
					return result{}, err
				}
			}
			items = append(items, activityView{
				recordFields(a.ID, a.CreatedAt, a.UpdatedAt), reference{decimalID(a.ActorMembershipID), row.ActorName},
				a.Action, typedReference{a.RecordType, decimalID(a.RecordID)}, instant(a.OccurredAt), before, after,
			})
		}
	}
	return result{status: http.StatusOK, value: page[activityView]{p, items, selected.Total}}, nil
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
