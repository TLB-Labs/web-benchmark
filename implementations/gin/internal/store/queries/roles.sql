-- name: RoleByID :one
SELECT sqlc.embed(r), ARRAY(
    SELECT p.name FROM role_permissions AS grant_row
    JOIN permissions AS p ON p.id = grant_row.permission_id
    WHERE (grant_row.organisation_id, grant_row.role_id) = (r.organisation_id, r.id)
    ORDER BY p.id
)::text[] AS grants
FROM roles AS r WHERE r.organisation_id = $1 AND r.id = $2;

-- name: ListOrganisationRoles :many
SELECT sqlc.embed(r), ARRAY(
    SELECT p.name FROM role_permissions AS grant_row
    JOIN permissions AS p ON p.id = grant_row.permission_id
    WHERE (grant_row.organisation_id, grant_row.role_id) = (r.organisation_id, r.id)
    ORDER BY p.id
)::text[] AS grants
FROM roles AS r WHERE r.organisation_id = $1
ORDER BY r.created_at DESC, CAST(r.id AS text) COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: OrganisationRoleCount :one
SELECT count(*) FROM roles WHERE organisation_id = $1;

-- name: InsertRole :one
INSERT INTO roles (organisation_id, name, is_administrator, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(at), sqlc.arg(at))
RETURNING *;

-- name: EditRole :one
UPDATE roles SET name = $3, updated_at = $4, version = version + 1
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: RemoveRole :exec
DELETE FROM roles WHERE organisation_id = $1 AND id = $2;

-- name: RecordRoleUse :exec
UPDATE roles SET ever_held = true WHERE organisation_id = $1 AND id = $2 AND NOT ever_held;

-- name: InsertMissingGrants :exec
INSERT INTO role_permissions (organisation_id, role_id, permission_id, created_at, updated_at)
SELECT sqlc.arg(organisation_id)::bigint, sqlc.arg(role_id)::bigint, id,
       sqlc.arg(at)::timestamptz, sqlc.arg(at)::timestamptz
FROM permissions WHERE name = ANY(sqlc.arg(grants)::text[])
ON CONFLICT (organisation_id, role_id, permission_id) DO NOTHING;

-- name: RemoveObsoleteGrants :exec
DELETE FROM role_permissions AS grant_row USING permissions AS p
WHERE grant_row.organisation_id = $1 AND grant_row.role_id = $2
  AND grant_row.permission_id = p.id AND NOT (p.name = ANY(sqlc.arg(grants)::text[]));
