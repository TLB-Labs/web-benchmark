package api

import (
	"context"
	"encoding/json"
	"reflect"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

func decimalID(id int64) string { return strconv.FormatInt(id, 10) }

func nullableID(id *int64) *string {
	if id == nil {
		return nil
	}
	value := decimalID(*id)
	return &value
}

func instant(at time.Time) string { return at.UTC().Format("2006-01-02T15:04:05.000Z") }

type record struct {
	ID        string `json:"id"`
	CreatedAt string `json:"createdAt"`
	UpdatedAt string `json:"updatedAt"`
}

func recordFields(id int64, created, updated time.Time) record {
	return record{decimalID(id), instant(created), instant(updated)}
}

type versioned struct {
	record
	Version int32 `json:"version"`
}

type reference struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type userResource struct {
	record
	Name  string `json:"name"`
	Email string `json:"email"`
}

func userView(row db.UserByIDRow) userResource {
	return userResource{recordFields(row.ID, row.CreatedAt, row.UpdatedAt), row.Name, row.Email}
}

type organisationResource struct {
	versioned
	Name     string `json:"name"`
	Currency string `json:"currency"`
	TimeZone string `json:"timeZone"`
}

func organisationView(row db.Organisation) organisationResource {
	return organisationResource{
		versioned{recordFields(row.ID, row.CreatedAt, row.UpdatedAt), row.Version},
		row.Name, row.Currency, row.TimeZone,
	}
}

type roleResource struct {
	versioned
	Name        string   `json:"name"`
	Permissions []string `json:"permissions"`
}

func roleView(row db.Role, grants []string) roleResource {
	return roleResource{versioned{recordFields(row.ID, row.CreatedAt, row.UpdatedAt), row.Version}, row.Name, grants}
}

type membershipResource struct {
	versioned
	UserID *string   `json:"userId"`
	Name   *string   `json:"name"`
	Role   reference `json:"role"`
	State  string    `json:"state"`
	Email  *string   `json:"email,omitempty"`
}

func membershipView(row db.Membership, role string, name, email *string) membershipResource {
	return membershipResource{
		versioned: versioned{recordFields(row.ID, row.CreatedAt, row.UpdatedAt), row.Version},
		UserID:    nullableID(row.UserID), Name: name,
		Role: reference{decimalID(row.RoleID), role}, State: row.State, Email: email,
	}
}

type myMembershipResource struct {
	membershipResource
	Organisation reference `json:"organisation"`
	Permissions  []string  `json:"permissions"`
}

type page[T any] struct {
	pagination
	Items []T   `json:"items"`
	Total int64 `json:"total"`
}

type values map[string]any

func organisationValues(row db.Organisation) values {
	return values{"name": row.Name, "currency": row.Currency, "timeZone": row.TimeZone}
}

func membershipValues(row db.Membership, name *string, email string) values {
	return values{"userId": nullableID(row.UserID), "name": name, "email": email, "roleId": decimalID(row.RoleID), "state": row.State}
}

func roleValues(row db.Role, grants []string) values {
	return values{"name": row.Name, "permissions": grants}
}

type activityWriter struct {
	queries                      *db.Queries
	organisationID, membershipID int64
	at                           time.Time
}

func (o *organisationScope) activity(at time.Time) activityWriter {
	return activityWriter{o.queries, o.id, o.actor.ID, at}
}

func activityJSON(fields values) ([]byte, error) {
	if fields == nil {
		return nil, nil // SQL NULL represents the missing side of a create or delete.
	}
	return json.Marshal(fields)
}

type activityAncestry struct {
	parentType            string
	parentID, workOrderID int64
}

func (a activityWriter) record(ctx context.Context, recordType string, id int64, action string, before, after values) error {
	return a.recordWithAncestry(ctx, recordType, id, action, before, after, nil)
}

func (a activityWriter) recordWithAncestry(ctx context.Context, recordType string, id int64, action string, before, after values, ancestry *activityAncestry) error {
	if before != nil && after != nil {
		previous, next := make(values), make(values)
		for field, value := range after {
			if !reflect.DeepEqual(before[field], value) {
				previous[field], next[field] = before[field], value
			}
		}
		before, after = previous, next
	}
	beforeJSON, err := activityJSON(before)
	if err != nil {
		return err
	}
	afterJSON, err := activityJSON(after)
	if err != nil {
		return err
	}
	params := db.AppendActivityParams{
		OrganisationID: a.organisationID, ActorMembershipID: a.membershipID, At: a.at,
		RecordType: recordType, RecordID: id, Action: action, BeforeValues: beforeJSON, AfterValues: afterJSON,
	}
	if ancestry != nil {
		params.ParentType = &ancestry.parentType
		params.ParentID = &ancestry.parentID
		if ancestry.workOrderID != 0 {
			params.WorkOrderID = &ancestry.workOrderID
		}
	}
	return a.queries.AppendActivity(ctx, params)
}

func createdIn(orgID int64, collection string, id int64, value any) result {
	return result{
		status: 201, value: value,
		location: "/organisations/" + decimalID(orgID) + "/" + collection + "/" + decimalID(id),
	}
}
