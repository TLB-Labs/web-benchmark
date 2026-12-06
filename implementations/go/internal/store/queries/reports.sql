-- name: GetReport :one
SELECT * FROM reports WHERE organisation_id = $1 AND requester_membership_id = $2 AND id = $3;

-- name: FindReportByKey :one
SELECT * FROM reports WHERE organisation_id = $1 AND requester_membership_id = $2 AND idempotency_key = $3;

-- name: CreateReport :one
INSERT INTO reports (organisation_id, requester_membership_id, project_id, idempotency_key,
    from_date, to_date, time_zone, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, sqlc.arg(command_time)::timestamptz, sqlc.arg(command_time))
RETURNING *;

-- name: ListReports :many
SELECT * FROM reports
WHERE organisation_id = $1 AND requester_membership_id = $2
    AND (sqlc.narg(state)::text IS NULL OR state = sqlc.narg(state))
ORDER BY created_at DESC, id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountReports :one
SELECT count(*) FROM reports
WHERE organisation_id = $1 AND requester_membership_id = $2
    AND (sqlc.narg(state)::text IS NULL OR state = sqlc.narg(state));

-- name: StartReport :one
UPDATE reports SET state = 'running', attempt_number = sqlc.arg(attempt_number), updated_at = clock_timestamp()
WHERE organisation_id = $1 AND id = $2 AND state IN ('queued', 'running') AND attempt_number < sqlc.arg(attempt_number)
RETURNING *;

-- name: FinishReport :one
UPDATE reports SET state = sqlc.arg(state), object_key = sqlc.narg(object_key), failure_code = sqlc.narg(failure_code),
    finished_at = sqlc.arg(finished_at)::timestamptz, updated_at = sqlc.arg(finished_at)
WHERE organisation_id = $1 AND id = $2 AND state IN ('queued', 'running')
    AND (sqlc.narg(attempt_number)::integer IS NULL OR attempt_number = sqlc.narg(attempt_number))
RETURNING *;

-- name: LockReportRequester :one
SELECT state FROM memberships WHERE organisation_id = $1 AND id = $2 FOR SHARE;

-- name: ListReportRows :many
SELECT c.name AS customer_name, p.name AS project_name, w.number, w.title AS work_order_title,
    (w.closed_at AT TIME ZONE sqlc.arg(time_zone)::text)::date AS closed_date,
    t.id AS task_id, t.title AS task_title, t.position,
    COALESCE(u.name, '')::text AS assignee_name, t.estimated_minutes, t.actual_minutes, t.hourly_rate_minor
FROM work_orders w
JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id AND t.state = 'done'
LEFT JOIN memberships m ON m.organisation_id = t.organisation_id AND m.id = t.assignee_membership_id
LEFT JOIN users u ON u.id = m.user_id
WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.state = 'closed'
    AND (sqlc.narg(project_id)::bigint IS NULL OR w.project_id = sqlc.narg(project_id))
    -- Widen the UTC range for the closed-time index, then check the exact local date.
    AND w.closed_at >= ((sqlc.arg(from_date)::date - 1)::timestamp AT TIME ZONE 'UTC')
    AND w.closed_at < ((sqlc.arg(to_date)::date + 2)::timestamp AT TIME ZONE 'UTC')
    AND (w.closed_at AT TIME ZONE sqlc.arg(time_zone))::date BETWEEN sqlc.arg(from_date)::date AND sqlc.arg(to_date)::date
    AND (sqlc.arg(all_work)::boolean OR w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    ))
    AND (w.number, t.position, t.id::text COLLATE "C") >
        (sqlc.arg(after_number)::bigint, sqlc.arg(after_position)::integer, sqlc.arg(after_task_id)::text COLLATE "C")
ORDER BY w.number, t.position, t.id::text COLLATE "C"
LIMIT sqlc.arg(batch_limit);
