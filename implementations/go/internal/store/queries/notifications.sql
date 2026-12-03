-- name: ActiveNotificationRecipients :many
SELECT id FROM memberships
WHERE organisation_id = $1 AND state = 'active' AND id = ANY(sqlc.arg(recipient_ids)::bigint[]);

-- name: WorkOrderSignatories :many
SELECT m.id FROM memberships m
JOIN role_permissions work ON work.organisation_id = m.organisation_id AND work.role_id = m.role_id
JOIN permissions work_grant ON work_grant.id = work.permission_id AND work_grant.name = 'see_all_work'
JOIN role_permissions sign ON sign.organisation_id = m.organisation_id AND sign.role_id = m.role_id
JOIN permissions sign_grant ON sign_grant.id = sign.permission_id AND sign_grant.name = 'sign_off_work_orders'
WHERE m.organisation_id = $1 AND m.state = 'active';

-- name: CreateNotification :one
INSERT INTO notifications (organisation_id, command_id, recipient_membership_id, actor_type, actor_membership_id, report_id, event_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (organisation_id, command_id, recipient_membership_id) DO NOTHING
RETURNING id;

-- name: CreateNotificationEvent :exec
INSERT INTO notification_events (organisation_id, notification_id, position, event, record_type, record_id,
    work_order_number, work_order_title, task_title)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9);

-- name: ListNotifications :many
SELECT sqlc.embed(n), u.name AS actor_name
FROM notifications n
LEFT JOIN memberships m ON m.organisation_id = n.organisation_id AND m.id = n.actor_membership_id
LEFT JOIN users u ON u.id = m.user_id
WHERE n.organisation_id = $1 AND n.recipient_membership_id = $2
    AND (sqlc.narg(read)::boolean IS NULL OR (n.read_at IS NOT NULL) = sqlc.narg(read))
ORDER BY n.created_at DESC, n.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountNotifications :one
SELECT count(*) FROM notifications
WHERE organisation_id = $1 AND recipient_membership_id = $2
    AND (sqlc.narg(read)::boolean IS NULL OR (read_at IS NOT NULL) = sqlc.narg(read));

-- name: ListNotificationEvents :many
SELECT * FROM notification_events
WHERE organisation_id = $1 AND notification_id = ANY(sqlc.arg(notification_ids)::bigint[])
ORDER BY notification_id, position;

-- name: GetNotification :one
SELECT id FROM notifications WHERE organisation_id = $1 AND recipient_membership_id = $2 AND id = $3;

-- name: MarkNotificationsRead :exec
UPDATE notifications SET read_at = sqlc.arg(command_time)::timestamptz, updated_at = sqlc.arg(command_time)
WHERE organisation_id = $1 AND recipient_membership_id = $2 AND read_at IS NULL
    AND (sqlc.narg(id)::bigint IS NULL OR id = sqlc.narg(id));
