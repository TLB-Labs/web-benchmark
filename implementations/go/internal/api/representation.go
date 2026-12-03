package api

import (
	"context"
	"encoding/json"
	"reflect"
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func publicID(id int64) string { return strconv.FormatInt(id, 10) }

func instant(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05.000Z") }

type record struct {
	ID        string `json:"id"`
	CreatedAt string `json:"createdAt"`
	UpdatedAt string `json:"updatedAt"`
}

func recordFields(id int64, createdAt, updatedAt time.Time) record {
	return record{publicID(id), instant(createdAt), instant(updatedAt)}
}

type versioned struct {
	record
	Version int32 `json:"version"`
}

type reference struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type userView struct {
	record
	Name  string `json:"name"`
	Email string `json:"email"`
}

func representUser(user db.GetUserRow) userView {
	return userView{recordFields(user.ID, user.CreatedAt, user.UpdatedAt), user.Name, asciiLower.Replace(user.Email)}
}

type organisationView struct {
	versioned
	Name     string `json:"name"`
	Currency string `json:"currency"`
	TimeZone string `json:"timeZone"`
}

func representOrganisation(org db.Organisation) organisationView {
	return organisationView{versioned{recordFields(org.ID, org.CreatedAt, org.UpdatedAt), org.Version}, org.Name, org.Currency, org.TimeZone}
}

type membershipView struct {
	versioned
	UserID *string   `json:"userId"`
	Name   *string   `json:"name"`
	Email  *string   `json:"email,omitempty"`
	Role   reference `json:"role"`
	State  string    `json:"state"`
}

func representMembership(member db.Membership, roleName string, name, email *string) membershipView {
	var userID *string
	if member.UserID != nil {
		id := publicID(*member.UserID)
		userID = &id
	}
	return membershipView{
		versioned: versioned{recordFields(member.ID, member.CreatedAt, member.UpdatedAt), member.Version},
		UserID:    userID, Name: name, Email: email, Role: reference{publicID(member.RoleID), roleName}, State: member.State,
	}
}

type myMembershipView struct {
	membershipView
	Organisation reference `json:"organisation"`
	Permissions  []string  `json:"permissions"`
}

type roleView struct {
	versioned
	Name        string   `json:"name"`
	Permissions []string `json:"permissions"`
}

func representRole(role db.Role, grants []string) roleView {
	return roleView{versioned{recordFields(role.ID, role.CreatedAt, role.UpdatedAt), role.Version}, role.Name, grants}
}

type page[T any] struct {
	Items  []T   `json:"items"`
	Offset int32 `json:"offset"`
	Limit  int32 `json:"limit"`
	Total  int64 `json:"total"`
}

type activityValues map[string]any

func organisationValues(org db.Organisation) activityValues {
	return activityValues{"name": org.Name, "currency": org.Currency, "timeZone": org.TimeZone}
}

func membershipValues(member db.Membership, name *string, email string) activityValues {
	view := representMembership(member, "", name, nil)
	return activityValues{"name": view.Name, "email": email, "userId": view.UserID, "roleId": view.Role.ID, "state": view.State}
}

func roleValues(role db.Role, grants []string) activityValues {
	return activityValues{"name": role.Name, "permissions": grants}
}

type activityWriter struct {
	queries *db.Queries
	orgID   int64
	actorID int64
	at      time.Time
}

type activityAncestry struct {
	parentType  string
	parentID    int64
	workOrderID int64
}

func (a activityWriter) record(ctx context.Context, recordType string, recordID int64, action string, before, after activityValues) error {
	return a.recordWithAncestry(ctx, recordType, recordID, action, before, after, nil)
}

func (a activityWriter) recordWithAncestry(ctx context.Context, recordType string, recordID int64, action string, before, after activityValues, ancestry *activityAncestry) error {
	if before != nil && after != nil {
		for key, previous := range before {
			if reflect.DeepEqual(previous, after[key]) {
				delete(before, key)
				delete(after, key)
			}
		}
	}
	args := db.CreateActivityParams{OrganisationID: a.orgID, ActorMembershipID: a.actorID, Action: action,
		RecordType: recordType, RecordID: recordID, CommandTime: a.at}
	if ancestry != nil {
		args.ParentType = &ancestry.parentType
		args.ParentID = &ancestry.parentID
		if ancestry.workOrderID != 0 {
			args.WorkOrderID = &ancestry.workOrderID
		}
	}
	var err error
	if before != nil {
		args.BeforeValues, err = json.Marshal(before)
		if err != nil {
			return err
		}
	}
	if after != nil {
		args.AfterValues, err = json.Marshal(after)
		if err != nil {
			return err
		}
	}
	return a.queries.CreateActivity(ctx, args)
}

func (s scope) activity(at time.Time) activityWriter {
	return activityWriter{s.queries, s.organisationID, s.actor.ID, at}
}
