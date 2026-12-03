// Package models maps Laravel records onto the platform-owned schema.
package models

import "time"

type Record struct {
	ID        int64
	CreatedAt time.Time
	UpdatedAt time.Time
}

type Versioned struct {
	Record
	Version int32 `db:",default"`
}

type User struct {
	Record
	Name         string
	Email        string
	PasswordHash string
}

type Organisation struct {
	Versioned
	Name     string
	Currency string
	TimeZone string
}

type Role struct {
	Versioned
	OrganisationID  int64
	Name            string
	IsAdministrator bool
	EverHeld        bool
}

type Membership struct {
	Versioned
	OrganisationID int64
	UserID         *int64
	InvitedEmail   *string
	RoleID         int64
	State          string
}

type Token struct {
	Record
	UserID    int64
	Digest    string
	IssuedAt  time.Time
	ExpiresAt time.Time
}
