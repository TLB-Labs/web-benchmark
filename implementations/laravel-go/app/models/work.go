package models

import "time"

type Customer struct {
	Versioned
	OrganisationID int64
	Name           string
	ContactName    *string
	Email          *string
	Phone          *string
	PostalAddress  *string
	Notes          *string
	State          string
}

type Project struct {
	Versioned
	OrganisationID int64
	CustomerID     int64
	Name           string
	Description    *string
	BudgetMinor    int64
	State          string
}

type WorkOrder struct {
	Versioned
	OrganisationID    int64
	ProjectID         int64
	OwnerMembershipID int64
	Number            int64
	Title             string
	Description       *string
	Priority          string
	DueDate           *time.Time
	State             string
	LastReason        *string
	ApprovedAt        *time.Time
	ClosedAt          *time.Time
}

type Task struct {
	Versioned
	OrganisationID       int64
	WorkOrderID          int64
	AssigneeMembershipID *int64
	Title                string
	Description          *string
	Position             int32
	EstimatedMinutes     int32
	ActualMinutes        *int32
	HourlyRateMinor      int64
	ScheduledStart       *time.Time
	ScheduledEnd         *time.Time
	State                string
	LastReason           *string
}
