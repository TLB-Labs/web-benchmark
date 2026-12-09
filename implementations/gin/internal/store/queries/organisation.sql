-- name: OrganisationByID :one
SELECT * FROM organisations WHERE id = $1;

-- name: LockOrganisation :one
SELECT id FROM organisations WHERE id = $1 FOR UPDATE;

-- name: ShareOrganisation :one
SELECT id FROM organisations WHERE id = $1 FOR SHARE;

-- name: InsertOrganisation :one
INSERT INTO organisations (name, currency, time_zone, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(at), sqlc.arg(at))
RETURNING *;

-- name: InitialiseWorkOrderCounter :exec
INSERT INTO work_order_counters (organisation_id, created_at, updated_at)
VALUES ($1, sqlc.arg(at), sqlc.arg(at));

-- name: EditOrganisation :one
UPDATE organisations
SET name = $2, time_zone = $3, updated_at = $4, version = version + 1
WHERE id = $1 RETURNING *;

-- name: ActorMembership :one
SELECT id, ARRAY(
    SELECT p.name FROM role_permissions AS grant_row
    JOIN permissions AS p ON p.id = grant_row.permission_id
    WHERE (grant_row.organisation_id, grant_row.role_id) = (m.organisation_id, m.role_id)
    ORDER BY p.id
)::text[] AS grants
FROM memberships AS m
WHERE m.organisation_id = $1 AND m.user_id = $2 AND m.state = 'active';

-- name: AppendActivity :exec
INSERT INTO activity_records (
    organisation_id, actor_membership_id, record_type, record_id, action,
    before_values, after_values, occurred_at, created_at, updated_at,
    parent_type, parent_id, work_order_id
) VALUES ($1, $2, $3, $4, $5, $6, $7, sqlc.arg(at), sqlc.arg(at), sqlc.arg(at),
    sqlc.narg(parent_type), sqlc.narg(parent_id), sqlc.narg(work_order_id));
