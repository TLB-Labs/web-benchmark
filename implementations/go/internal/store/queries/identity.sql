-- name: FindUserByEmail :one
SELECT id, name FROM users WHERE lower(btrim(email) COLLATE "C") = $1;

-- name: FindCredentials :one
SELECT id, password_hash FROM users WHERE lower(btrim(email) COLLATE "C") = $1;

-- name: GetUser :one
SELECT id, name, email, created_at, updated_at FROM users WHERE id = $1;

-- name: CreateUser :one
INSERT INTO users (name, email, password_hash, created_at, updated_at)
VALUES ($1, $2, $3, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING id, name, email, created_at, updated_at;

-- name: CreateToken :exec
INSERT INTO tokens (user_id, digest, issued_at, expires_at, created_at, updated_at)
VALUES ($1, $2, $3, $4, $3, $3);

-- name: FindActiveToken :one
SELECT user_id FROM tokens WHERE digest = $1 AND expires_at > now();

-- name: DeleteToken :exec
DELETE FROM tokens WHERE digest = $1 AND user_id = $2;

-- name: LockEmail :exec
SELECT pg_advisory_xact_lock(hashtextextended(sqlc.arg(email)::text, 0));

-- name: ListInvitations :many
SELECT * FROM memberships WHERE state = 'invited'
    AND lower(btrim(invited_email) COLLATE "C") = $1
ORDER BY organisation_id;

-- name: ActivateInvitation :one
UPDATE memberships SET user_id = $3, invited_email = NULL, state = 'active',
    version = version + 1, updated_at = $4
WHERE organisation_id = $1 AND id = $2 AND state = 'invited'
RETURNING *;
