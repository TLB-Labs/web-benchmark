-- name: GetComment :one
SELECT sqlc.embed(c), u.name AS author_name
FROM comments c
JOIN memberships m ON m.organisation_id = c.organisation_id AND m.id = c.author_membership_id
JOIN users u ON u.id = m.user_id
WHERE c.organisation_id = $1 AND c.id = $2;

-- name: ListComments :many
SELECT sqlc.embed(c), u.name AS author_name
FROM comments c
JOIN memberships m ON m.organisation_id = c.organisation_id AND m.id = c.author_membership_id
JOIN users u ON u.id = m.user_id
WHERE c.organisation_id = $1 AND (c.work_order_id = sqlc.narg(work_order_id) OR c.task_id = sqlc.narg(task_id))
ORDER BY c.created_at DESC, c.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountComments :one
SELECT count(*) FROM comments
WHERE organisation_id = $1 AND (work_order_id = sqlc.narg(work_order_id) OR task_id = sqlc.narg(task_id));

-- name: CreateComment :one
INSERT INTO comments (organisation_id, author_membership_id, work_order_id, task_id, body, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, sqlc.arg(command_time)::timestamptz, sqlc.arg(command_time))
RETURNING *;

-- name: UpdateComment :one
UPDATE comments SET body = $3, version = version + 1, updated_at = sqlc.arg(command_time)::timestamptz
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: DeleteComment :exec
DELETE FROM comments WHERE organisation_id = $1 AND id = $2;

-- name: GetAttachment :one
SELECT * FROM attachments WHERE organisation_id = $1 AND id = $2;

-- name: ListAttachments :many
SELECT sqlc.embed(a), u.name AS uploader_name
FROM attachments a
JOIN memberships m ON m.organisation_id = a.organisation_id AND m.id = a.uploader_membership_id
JOIN users u ON u.id = m.user_id
WHERE a.organisation_id = $1 AND (a.project_id = sqlc.narg(project_id)
    OR a.work_order_id = sqlc.narg(work_order_id) OR a.task_id = sqlc.narg(task_id))
ORDER BY a.created_at DESC, a.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountAttachments :one
SELECT count(*) FROM attachments
WHERE organisation_id = $1 AND (project_id = sqlc.narg(project_id)
    OR work_order_id = sqlc.narg(work_order_id) OR task_id = sqlc.narg(task_id));

-- name: CreateAttachment :one
INSERT INTO attachments (organisation_id, uploader_membership_id, project_id, work_order_id, task_id,
    object_key, file_name, media_type, size_bytes, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, sqlc.arg(command_time)::timestamptz, sqlc.arg(command_time))
RETURNING *;

-- name: DeleteAttachment :exec
DELETE FROM attachments WHERE organisation_id = $1 AND id = $2;
