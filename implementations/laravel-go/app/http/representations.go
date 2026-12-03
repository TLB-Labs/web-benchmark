package httpapi

import (
	"strconv"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
)

func wireID(id int64) string { return strconv.FormatInt(id, 10) }

func instant(when time.Time) string { return when.UTC().Format("2006-01-02T15:04:05.000Z") }

type recordView struct {
	ID        string `json:"id"`
	CreatedAt string `json:"createdAt"`
	UpdatedAt string `json:"updatedAt"`
}

func record(row models.Record) recordView {
	return recordView{wireID(row.ID), instant(row.CreatedAt), instant(row.UpdatedAt)}
}

type versionedView struct {
	recordView
	Version int32 `json:"version"`
}

func versioned(row models.Versioned) versionedView {
	return versionedView{record(row.Record), row.Version}
}

type userView struct {
	recordView
	Name  string `json:"name"`
	Email string `json:"email"`
}

func userRepresentation(row models.User) userView {
	return userView{record(row.Record), row.Name, lowerASCII(trimSpaces(row.Email))}
}

type organisationView struct {
	versionedView
	Name     string `json:"name"`
	Currency string `json:"currency"`
	TimeZone string `json:"timeZone"`
}

func organisationRepresentation(row models.Organisation) organisationView {
	return organisationView{versioned(row.Versioned), row.Name, row.Currency, row.TimeZone}
}

type reference struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type membershipView struct {
	versionedView
	UserID *string   `json:"userId"`
	Name   *string   `json:"name"`
	Email  *string   `json:"email,omitempty"`
	Role   reference `json:"role"`
	State  string    `json:"state"`
}

func membershipRepresentation(row directory.Membership, showEmail bool) membershipView {
	view := membershipView{
		versionedView: versioned(row.Versioned), Name: row.Name, State: row.State,
		Role: reference{wireID(row.RoleID), row.RoleName},
	}
	if row.UserID != nil {
		id := wireID(*row.UserID)
		view.UserID = &id
	}
	if showEmail {
		view.Email = &row.Email
	}
	return view
}

type myMembershipView struct {
	membershipView
	Organisation reference `json:"organisation"`
	Permissions  []string  `json:"permissions"`
}

type roleView struct {
	versionedView
	Name        string   `json:"name"`
	Permissions []string `json:"permissions"`
}

func roleRepresentation(row directory.Role) roleView {
	return roleView{versioned(row.Versioned), row.Name, row.Permissions}
}

type pageView[T any] struct {
	Items  []T `json:"items"`
	Offset int `json:"offset"`
	Limit  int `json:"limit"`
	Total  int `json:"total"`
}
