package models

import "time"

type Comment struct {
	Versioned
	OrganisationID      int64
	AuthorMembershipID  int64
	WorkOrderID, TaskID *int64
	Body                string
}

type Attachment struct {
	Record
	OrganisationID                 int64
	UploaderMembershipID           int64
	ProjectID, WorkOrderID, TaskID *int64
	ObjectKey, FileName, MediaType string
	SizeBytes                      int32
}

type ActivityRecord struct {
	Record
	ActorMembershipID         int64
	Action, RecordType        string
	RecordID                  int64
	OccurredAt                time.Time
	BeforeValues, AfterValues *string
}

type Notification struct {
	Record
	ActorMembershipID *int64
	EventAt           time.Time
	ReadAt            *time.Time
}

type NotificationEvent struct {
	NotificationID            int64
	Event, RecordType         string
	RecordID                  int64
	WorkOrderNumber           *int64
	WorkOrderTitle, TaskTitle *string
}

type Report struct {
	Record
	OrganisationID, RequesterMembershipID int64
	ProjectID                             *int64
	IdempotencyKey                        string
	FromDate, ToDate                      time.Time
	TimeZone, State                       string
	AttemptNumber                         int
	ObjectKey, FailureCode                *string
	FinishedAt                            *time.Time
}
