-- The task handlers resolve the containing work order's visibility before using a task.
-- name: GetWorkTask :one
SELECT sqlc.embed(t), u.name AS assignee_name
FROM tasks t
LEFT JOIN memberships assignee ON assignee.organisation_id = t.organisation_id AND assignee.id = t.assignee_membership_id
LEFT JOIN users u ON u.id = assignee.user_id
WHERE t.organisation_id = $1 AND t.id = $2;

-- name: ListWorkTasks :many
SELECT sqlc.embed(t), u.name AS assignee_name
FROM tasks t
LEFT JOIN memberships assignee ON assignee.organisation_id = t.organisation_id AND assignee.id = t.assignee_membership_id
LEFT JOIN users u ON u.id = assignee.user_id
WHERE t.organisation_id = $1 AND t.work_order_id = $2
ORDER BY t.position, t.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountWorkTasks :one
SELECT count(*) FROM tasks WHERE organisation_id = $1 AND work_order_id = $2;

-- name: GetVisibleTasksByID :many
SELECT t.*
FROM tasks t JOIN work_orders w ON w.organisation_id = t.organisation_id AND w.id = t.work_order_id
WHERE t.organisation_id = sqlc.arg(organisation_id) AND t.id = ANY(sqlc.arg(task_ids)::bigint[])
    AND (sqlc.arg(all_work)::boolean OR w.owner_membership_id = sqlc.arg(actor_id)::bigint OR EXISTS (
    SELECT 1 FROM tasks assigned
    WHERE assigned.organisation_id = w.organisation_id AND assigned.work_order_id = w.id
        AND assigned.assignee_membership_id = sqlc.arg(actor_id)
))
ORDER BY t.id;

-- name: ListUnfinishedTasks :many
SELECT * FROM tasks
WHERE organisation_id = $1 AND work_order_id = $2 AND state IN ('to_do', 'in_progress', 'blocked')
ORDER BY id;

-- name: TaskScheduleOverlaps :one
SELECT EXISTS (
    SELECT 1 FROM tasks
    WHERE organisation_id = sqlc.arg(organisation_id) AND id <> sqlc.arg(id)
        AND assignee_membership_id = sqlc.narg(assignee_membership_id)
        AND state IN ('to_do', 'in_progress', 'blocked')
        AND scheduled_start < sqlc.narg(scheduled_end)::timestamptz
        AND scheduled_end > sqlc.narg(scheduled_start)::timestamptz
);

-- name: CreateTask :one
INSERT INTO tasks (organisation_id, work_order_id, assignee_membership_id, title, description, position,
    estimated_minutes, hourly_rate_minor, scheduled_start, scheduled_end, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateTask :exec
UPDATE tasks SET assignee_membership_id = $3, title = $4, description = $5, position = $6, estimated_minutes = $7,
    actual_minutes = $8, hourly_rate_minor = $9, scheduled_start = $10, scheduled_end = $11, state = $12,
    last_reason = $13, version = version + 1, updated_at = $14
WHERE organisation_id = $1 AND id = $2;

-- name: DeleteWorkTask :exec
DELETE FROM tasks WHERE organisation_id = $1 AND id = $2;

-- name: DeleteTaskComments :many
DELETE FROM comments WHERE organisation_id = $1 AND task_id = $2
RETURNING id, author_membership_id;

-- name: DeleteTaskAttachments :many
DELETE FROM attachments WHERE organisation_id = $1 AND task_id = $2
RETURNING id, uploader_membership_id, file_name, media_type, size_bytes;
