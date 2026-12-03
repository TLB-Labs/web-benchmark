-- name: UserByEmail :one
SELECT id, name, email FROM users WHERE lower(btrim(email) COLLATE "C") = $1;

-- name: CredentialsByEmail :one
SELECT id, password_hash FROM users WHERE lower(btrim(email) COLLATE "C") = $1;

-- name: UserByID :one
SELECT id, name, email, created_at, updated_at FROM users WHERE id = $1;

-- name: InsertUser :one
INSERT INTO users (name, email, password_hash, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(at), sqlc.arg(at))
RETURNING id, name, email, created_at, updated_at;

-- name: StoreToken :exec
INSERT INTO tokens (user_id, digest, issued_at, expires_at, created_at, updated_at)
VALUES ($1, $2, $3, $4, $3, $3);

-- name: TokenUser :one
SELECT user_id FROM tokens WHERE digest = $1 AND expires_at > statement_timestamp();

-- name: RevokeToken :exec
DELETE FROM tokens WHERE user_id = $1 AND digest = $2;

-- name: LockInvitationAddress :exec
SELECT pg_advisory_xact_lock(hashtextextended(sqlc.arg(address)::text, 0));

-- name: PendingInvitations :many
SELECT id, organisation_id FROM memberships
WHERE state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = $1
ORDER BY organisation_id;

-- name: AcceptInvitation :one
UPDATE memberships
SET user_id = $3, invited_email = NULL, state = 'active', version = version + 1, updated_at = $4
WHERE organisation_id = $1 AND id = $2 AND state = 'invited'
RETURNING *;
