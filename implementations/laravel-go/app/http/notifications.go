package httpapi

import (
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/web"
)

type notificationRow struct {
	models.Notification
	ActorName *string
}

type notificationView struct {
	recordView
	Actor      any                     `json:"actor"`
	OccurredAt string                  `json:"occurredAt"`
	ReadAt     *string                 `json:"readAt"`
	Events     []notificationEventView `json:"events"`
}

type notificationEventView struct {
	Type            string          `json:"type"`
	Record          recordReference `json:"record"`
	WorkOrderNumber *int64          `json:"workOrderNumber"`
	WorkOrderTitle  *string         `json:"workOrderTitle"`
	TaskTitle       *string         `json:"taskTitle"`
}

func notificationQuery(r *web.Request) *db.Query {
	member := scope(r).actor.Membership
	return db.Table("notifications").WhereEq("notifications.organisation_id", member.OrganisationID).
		WhereEq("notifications.recipient_membership_id", member.ID)
}

func listNotifications(r *web.Request) *web.Response {
	page, fields, err := pageParameters(r, map[string]queryRule{"read": queryChoice("true", "false")})
	if err != nil {
		return fail(err)
	}
	query := notificationQuery(r)
	switch fields["read"] {
	case "true":
		query = query.WhereNotNull("notifications.read_at")
	case "false":
		query = query.WhereNull("notifications.read_at")
	}
	total, err := query.Count(r)
	if err != nil {
		return fail(err)
	}
	rows, err := directory.Latest(query.LeftJoinOn("memberships", func(on *db.Query) *db.Query {
		return on.WhereColumn("memberships.id", "=", "notifications.actor_membership_id").
			WhereColumn("memberships.organisation_id", "=", "notifications.organisation_id")
	}).LeftJoin("users", "users.id", "=", "memberships.user_id").
		Select("notifications.*", "users.name as actor_name"), "notifications.id", "notifications.created_at", page).
		Get[notificationRow](r)
	if err != nil {
		return fail(err)
	}

	grouped := make(map[int64][]notificationEventView, len(rows))
	if len(rows) > 0 {
		ids := mapRows(rows, func(row notificationRow) int64 { return row.ID })
		events, err := db.Table("notification_events").WhereEq("organisation_id", scope(r).actor.Membership.OrganisationID).
			WhereRaw("notification_id = ANY(CAST(? AS bigint[]))", ids).OrderBy("position").Get[models.NotificationEvent](r)
		if err != nil {
			return fail(err)
		}
		for _, event := range events {
			grouped[event.NotificationID] = append(grouped[event.NotificationID], notificationEventView{
				event.Event, recordReference{event.RecordType, wireID(event.RecordID)}, event.WorkOrderNumber, event.WorkOrderTitle, event.TaskTitle,
			})
		}
	}
	items := mapRows(rows, func(row notificationRow) notificationView {
		var actor any = struct {
			Type string `json:"type"`
		}{"worker"}
		if row.ActorMembershipID != nil {
			actor = reference{wireID(*row.ActorMembershipID), *row.ActorName}
		}
		return notificationView{record(row.Record), actor, instant(row.EventAt), nullableInstant(row.ReadAt), grouped[row.ID]}
	})
	return web.JSON(pageView[notificationView]{items, page.Offset, page.Limit, total})
}

func nullableInstant(value *time.Time) *string {
	if value == nil {
		return nil
	}
	text := instant(*value)
	return &text
}

func markNotifications(r *web.Request) *web.Response {
	return markRead(r, notificationQuery(r))
}

func markNotification(r *web.Request) *web.Response {
	id, err := pathID(r, "notificationId")
	if err != nil {
		return fail(err)
	}
	target := notificationQuery(r).WhereEq("id", id)
	exists, err := target.Exists(r)
	if err != nil {
		return fail(err)
	}
	if !exists {
		return fail(notFound.with())
	}
	return web.Handler(func(r *web.Request) *web.Response { return markRead(r, target) }).
		Through(web.MiddlewareFunc(noQuery), web.MiddlewareFunc(requireJSON))(r)
}

func markRead(r *web.Request, target *db.Query) *web.Response {
	body := jsonBody(r)
	raw, present := body.members["read"]
	delete(body.members, "read")
	switch {
	case !present:
		body.add("read", "required")
	case raw.Kind() != 't' && raw.Kind() != 'f':
		body.add("read", "invalid_type")
	case raw.Kind() == 'f':
		body.add("read", "invalid_value")
	}
	if err := body.finish(); err != nil {
		return fail(err)
	}
	now := time.Now().UTC()
	if _, err := target.WhereNull("read_at").Update(r, db.Values{"read_at": now, "updated_at": now}); err != nil {
		return fail(err)
	}
	return web.NoContent()
}
