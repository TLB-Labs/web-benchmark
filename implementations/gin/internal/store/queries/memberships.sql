-- name: MembershipByID :one
SELECT sqlc.embed(m), r.name AS role_name, r.is_administrator,
       u.name AS user_name, coalesce(u.email, m.invited_email)::text AS email, ARRAY(
    SELECT p.name FROM role_permissions AS grant_row
    JOIN permissions AS p ON p.id = grant_row.permission_id
    WHERE (grant_row.organisation_id, grant_row.role_id) = (m.organisation_id, m.role_id)
    ORDER BY p.id
)::text[] AS grants
FROM memberships AS m
JOIN roles AS r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
LEFT JOIN users AS u ON u.id = m.user_id
WHERE m.organisation_id = $1 AND m.id = $2;

-- name: LockMembership :one
SELECT id FROM memberships WHERE organisation_id = $1 AND id = $2 FOR UPDATE;

-- name: ListOrganisationMemberships :many
SELECT sqlc.embed(m), r.name AS role_name, u.name AS user_name,
       coalesce(u.email, m.invited_email)::text AS email
FROM memberships AS m
JOIN roles AS r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
LEFT JOIN users AS u ON u.id = m.user_id
WHERE m.organisation_id = $1 AND (sqlc.arg(state_filter)::text = '' OR m.state = sqlc.arg(state_filter))
ORDER BY m.created_at DESC, CAST(m.id AS text) COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: OrganisationMembershipCount :one
SELECT count(*) FROM memberships
WHERE organisation_id = $1 AND (sqlc.arg(state_filter)::text = '' OR state = sqlc.arg(state_filter));

-- name: ListUserMemberships :many
SELECT sqlc.embed(m), r.name AS role_name, o.name AS organisation_name, u.name AS user_name, ARRAY(
    SELECT p.name FROM role_permissions AS grant_row
    JOIN permissions AS p ON p.id = grant_row.permission_id
    WHERE (grant_row.organisation_id, grant_row.role_id) = (m.organisation_id, m.role_id)
    ORDER BY p.id
)::text[] AS grants
FROM memberships AS m
JOIN organisations AS o ON o.id = m.organisation_id
JOIN roles AS r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
JOIN users AS u ON u.id = m.user_id
WHERE m.user_id = $1 AND (sqlc.arg(state_filter)::text = '' OR m.state = sqlc.arg(state_filter))
ORDER BY m.created_at DESC, CAST(m.id AS text) COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: UserMembershipCount :one
SELECT count(*) FROM memberships
WHERE user_id = $1 AND (sqlc.arg(state_filter)::text = '' OR state = sqlc.arg(state_filter));

-- name: InsertMembership :one
INSERT INTO memberships (organisation_id, user_id, invited_email, role_id, state, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, sqlc.arg(at), sqlc.arg(at))
RETURNING *;

-- name: EditMembership :one
UPDATE memberships SET role_id = $3, state = $4, updated_at = $5, version = version + 1
WHERE organisation_id = $1 AND id = $2
RETURNING *;

-- name: ActiveAdministratorCount :one
SELECT count(*) FROM memberships AS m
JOIN roles AS r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
WHERE m.organisation_id = $1 AND m.state = 'active' AND r.is_administrator;

-- name: HasOpenAssignments :one
SELECT (EXISTS (
    SELECT FROM work_orders AS w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.owner_membership_id = sqlc.arg(membership_id)
        AND state NOT IN ('closed', 'cancelled')
) OR EXISTS (
    SELECT FROM tasks AS t
    WHERE t.organisation_id = sqlc.arg(organisation_id) AND t.assignee_membership_id = sqlc.arg(membership_id)
        AND state IN ('to_do', 'in_progress', 'blocked')
))::boolean;

-- name: HasMembershipForAddress :one
SELECT EXISTS (
    SELECT FROM memberships AS m
    WHERE m.organisation_id = $1 AND m.user_id = sqlc.narg(user_id)
    UNION ALL
    SELECT FROM memberships AS m
    WHERE m.organisation_id = $1 AND m.state = 'invited'
        AND lower(btrim(m.invited_email) COLLATE "C") = sqlc.arg(address)
);
