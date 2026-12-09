-- name: GetOrganisation :one
SELECT * FROM organisations WHERE id = $1;

-- name: LockOrganisation :one
SELECT id FROM organisations WHERE id = $1 FOR UPDATE;

-- name: ShareOrganisation :one
SELECT id FROM organisations WHERE id = $1 FOR SHARE;

-- name: CreateOrganisation :one
INSERT INTO organisations (name, currency, time_zone, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: CreateWorkOrderCounter :exec
INSERT INTO work_order_counters (organisation_id, created_at, updated_at)
VALUES ($1, sqlc.arg(command_time), sqlc.arg(command_time));

-- name: UpdateOrganisation :one
UPDATE organisations SET name = $2, time_zone = $3, version = version + 1, updated_at = $4
WHERE id = $1 RETURNING *;

-- name: ActiveMembership :one
SELECT m.id, ARRAY(
    SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
    WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id ORDER BY p.id
)::text[] AS permissions
FROM memberships m
WHERE m.organisation_id = $1 AND m.user_id = $2 AND m.state = 'active';

-- name: MembershipExists :one
SELECT EXISTS (
    SELECT 1 FROM memberships m WHERE m.organisation_id = $1 AND m.user_id = sqlc.narg(user_id)
    UNION ALL
    SELECT 1 FROM memberships m WHERE m.organisation_id = $1 AND state = 'invited'
        AND lower(btrim(m.invited_email) COLLATE "C") = sqlc.arg(email)
);

-- name: CountActiveAdministrators :one
SELECT count(*) FROM memberships m JOIN roles r
    ON r.organisation_id = m.organisation_id AND r.id = m.role_id
WHERE m.organisation_id = $1 AND m.state = 'active' AND r.is_administrator;

-- name: MembershipHasUnfinishedWork :one
SELECT EXISTS (
    SELECT 1 FROM work_orders w WHERE w.organisation_id = sqlc.arg(organisation_id)
        AND owner_membership_id = sqlc.arg(membership_id) AND state NOT IN ('closed', 'cancelled')
    UNION ALL
    SELECT 1 FROM tasks t WHERE t.organisation_id = sqlc.arg(organisation_id)
        AND assignee_membership_id = sqlc.arg(membership_id) AND state IN ('to_do', 'in_progress', 'blocked')
);

-- name: CreateMembership :one
INSERT INTO memberships (organisation_id, role_id, user_id, invited_email, state, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateMembership :one
UPDATE memberships SET role_id = $3, state = $4, version = version + 1, updated_at = $5
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: GetMembership :one
SELECT sqlc.embed(m), r.name AS role_name, r.is_administrator, u.name AS user_name,
    COALESCE(u.email, m.invited_email)::text AS email,
    ARRAY(
        SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
        WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id ORDER BY p.id
    )::text[] AS permissions
FROM memberships m
JOIN roles r ON r.organisation_id = m.organisation_id AND r.id = m.role_id
LEFT JOIN users u ON u.id = m.user_id
WHERE m.organisation_id = $1 AND m.id = $2;

-- name: ListMemberships :many
SELECT sqlc.embed(m), r.name AS role_name, u.name AS user_name,
    COALESCE(u.email, m.invited_email)::text AS email
FROM memberships m
JOIN roles r ON r.organisation_id = m.organisation_id AND r.id = m.role_id
LEFT JOIN users u ON u.id = m.user_id
WHERE m.organisation_id = $1 AND (sqlc.arg(state_filter)::text = '' OR m.state = sqlc.arg(state_filter))
ORDER BY m.created_at DESC, m.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountMemberships :one
SELECT count(*) FROM memberships
WHERE organisation_id = $1 AND (sqlc.arg(state_filter)::text = '' OR state = sqlc.arg(state_filter));

-- name: ListMyMemberships :many
SELECT sqlc.embed(m), r.name AS role_name, u.name AS user_name, o.name AS organisation_name,
    ARRAY(
        SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
        WHERE rp.organisation_id = m.organisation_id AND rp.role_id = m.role_id ORDER BY p.id
    )::text[] AS permissions
FROM memberships m
JOIN roles r ON r.organisation_id = m.organisation_id AND r.id = m.role_id
JOIN users u ON u.id = m.user_id
JOIN organisations o ON o.id = m.organisation_id
WHERE m.user_id = $1 AND (sqlc.arg(state_filter)::text = '' OR m.state = sqlc.arg(state_filter))
ORDER BY m.created_at DESC, m.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountMyMemberships :one
SELECT count(*) FROM memberships
WHERE user_id = $1 AND (sqlc.arg(state_filter)::text = '' OR state = sqlc.arg(state_filter));

-- name: ListRoles :many
SELECT sqlc.embed(r), ARRAY(
    SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
    WHERE rp.organisation_id = r.organisation_id AND rp.role_id = r.id ORDER BY p.id
)::text[] AS permissions
FROM roles r WHERE r.organisation_id = $1
ORDER BY r.created_at DESC, r.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountRoles :one
SELECT count(*) FROM roles WHERE organisation_id = $1;

-- name: GetRole :one
SELECT sqlc.embed(r), ARRAY(
    SELECT p.name FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
    WHERE rp.organisation_id = r.organisation_id AND rp.role_id = r.id ORDER BY p.id
)::text[] AS permissions
FROM roles r WHERE r.organisation_id = $1 AND r.id = $2;

-- name: CreateRole :one
INSERT INTO roles (organisation_id, name, is_administrator, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateRole :one
UPDATE roles SET name = $3, version = version + 1, updated_at = $4
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: DeleteRole :exec
DELETE FROM roles WHERE organisation_id = $1 AND id = $2;

-- name: MarkRoleHeld :exec
UPDATE roles SET ever_held = true WHERE organisation_id = $1 AND id = $2 AND NOT ever_held;

-- name: AddRoleGrants :exec
INSERT INTO role_permissions (organisation_id, role_id, permission_id, created_at, updated_at)
SELECT sqlc.arg(organisation_id)::bigint, sqlc.arg(role_id)::bigint, id,
    sqlc.arg(command_time)::timestamptz, sqlc.arg(command_time)::timestamptz
FROM permissions WHERE name = ANY(sqlc.arg(added_grants)::text[]);

-- name: RemoveRoleGrants :exec
DELETE FROM role_permissions rp USING permissions p
WHERE rp.organisation_id = $1 AND rp.role_id = $2 AND rp.permission_id = p.id
    AND p.name = ANY(sqlc.arg(removed_grants)::text[]);

-- name: CreateActivity :exec
INSERT INTO activity_records (organisation_id, actor_membership_id, action, record_type, record_id,
    occurred_at, created_at, updated_at, before_values, after_values, parent_type, parent_id, work_order_id)
VALUES ($1, $2, $3, $4, $5, sqlc.arg(command_time), sqlc.arg(command_time), sqlc.arg(command_time),
    sqlc.narg(before_values), sqlc.narg(after_values), sqlc.narg(parent_type), sqlc.narg(parent_id), sqlc.narg(work_order_id));

-- name: LockMembership :one
SELECT id FROM memberships WHERE organisation_id = $1 AND id = $2 FOR UPDATE;
