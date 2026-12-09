-- name: GetVisibleWorkOrder :one
SELECT sqlc.embed(w), p.name AS project_name, c.id AS customer_id, c.name AS customer_name, u.name AS owner_name, p.state AS project_state, c.state AS customer_state
FROM work_orders w
JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
JOIN memberships owner ON owner.organisation_id = w.organisation_id AND owner.id = w.owner_membership_id
JOIN users u ON u.id = owner.user_id
WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id = sqlc.arg(id) AND (sqlc.arg(all_work)::boolean OR w.owner_membership_id = sqlc.arg(actor_id)::bigint OR EXISTS (
    SELECT 1 FROM tasks assigned
    WHERE assigned.organisation_id = w.organisation_id AND assigned.work_order_id = w.id
        AND assigned.assignee_membership_id = sqlc.arg(actor_id)
));

-- name: ListWorkOrders :many
SELECT sqlc.embed(w), p.name AS project_name, u.name AS owner_name
FROM work_orders w
JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
JOIN memberships owner ON owner.organisation_id = w.organisation_id AND owner.id = w.owner_membership_id
JOIN users u ON u.id = owner.user_id
WHERE w.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR w.id IN (
    SELECT owned.id FROM work_orders owned
    WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
    UNION
    SELECT assigned.work_order_id FROM tasks assigned
    WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
))
    AND (sqlc.arg(include_archived)::boolean OR (p.state = 'active' AND c.state = 'active'))
    AND (sqlc.narg(project_filter)::bigint IS NULL OR w.project_id = sqlc.narg(project_filter))
    AND (sqlc.narg(owner_filter)::bigint IS NULL OR w.owner_membership_id = sqlc.narg(owner_filter))
    AND (sqlc.narg(assignee_filter)::bigint IS NULL OR w.id IN (
        SELECT t.work_order_id FROM tasks t
        WHERE t.organisation_id = sqlc.arg(organisation_id) AND t.assignee_membership_id = sqlc.narg(assignee_filter)
    ))
    AND (sqlc.narg(state_filter)::text IS NULL OR w.state = sqlc.narg(state_filter))
    AND (sqlc.narg(priority_filter)::text IS NULL OR w.priority = sqlc.narg(priority_filter))
    AND (sqlc.narg(overdue_filter)::boolean IS NULL OR sqlc.narg(overdue_filter) = COALESCE(w.due_date < sqlc.arg(today)::date AND w.state IN ('draft', 'approved', 'in_progress'), false))
    AND (sqlc.narg(search)::text IS NULL OR w.number = sqlc.narg(number_filter)::bigint OR
        translate(w.title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE sqlc.narg(search))
ORDER BY w.number DESC
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountWorkOrders :one
SELECT count(*)
FROM work_orders w
JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE w.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR w.id IN (
    SELECT owned.id FROM work_orders owned
    WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
    UNION
    SELECT assigned.work_order_id FROM tasks assigned
    WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
))
    AND (sqlc.arg(include_archived)::boolean OR (p.state = 'active' AND c.state = 'active'))
    AND (sqlc.narg(project_filter)::bigint IS NULL OR w.project_id = sqlc.narg(project_filter))
    AND (sqlc.narg(owner_filter)::bigint IS NULL OR w.owner_membership_id = sqlc.narg(owner_filter))
    AND (sqlc.narg(assignee_filter)::bigint IS NULL OR w.id IN (
        SELECT t.work_order_id FROM tasks t
        WHERE t.organisation_id = sqlc.arg(organisation_id) AND t.assignee_membership_id = sqlc.narg(assignee_filter)
    ))
    AND (sqlc.narg(state_filter)::text IS NULL OR w.state = sqlc.narg(state_filter))
    AND (sqlc.narg(priority_filter)::text IS NULL OR w.priority = sqlc.narg(priority_filter))
    AND (sqlc.narg(overdue_filter)::boolean IS NULL OR sqlc.narg(overdue_filter) = COALESCE(w.due_date < sqlc.arg(today)::date AND w.state IN ('draft', 'approved', 'in_progress'), false))
    AND (sqlc.narg(search)::text IS NULL OR w.number = sqlc.narg(number_filter)::bigint OR
        translate(w.title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE sqlc.narg(search));

-- name: GetWorkOrderRollup :one
SELECT
    COALESCE(sum((t.estimated_minutes * t.hourly_rate_minor + 30) / 60) FILTER (WHERE t.state <> 'cancelled'), 0)::text AS estimated,
    COALESCE(sum((t.actual_minutes * t.hourly_rate_minor + 30) / 60) FILTER (WHERE t.state = 'done'), 0)::text AS actual,
    count(*) FILTER (WHERE t.state <> 'cancelled') AS eligible,
    count(*) FILTER (WHERE t.state = 'done') AS done,
    count(*) FILTER (WHERE t.state IN ('to_do', 'in_progress', 'blocked')) AS unfinished
FROM tasks t WHERE t.organisation_id = $1 AND t.work_order_id = $2;

-- name: AllocateWorkOrderNumber :one
UPDATE work_order_counters SET last_number = last_number + 1, updated_at = $2
WHERE organisation_id = $1 RETURNING last_number;

-- name: CreateWorkOrder :one
INSERT INTO work_orders (organisation_id, project_id, owner_membership_id, number, title, description, priority,
    due_date, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateWorkOrder :exec
UPDATE work_orders SET owner_membership_id = $3, title = $4, description = $5, priority = $6, due_date = $7,
    state = $8, last_reason = $9, approved_at = $10, closed_at = $11, version = version + 1, updated_at = $12
WHERE organisation_id = $1 AND id = $2;

-- name: AdvanceWorkOrder :exec
UPDATE work_orders SET version = version + 1, updated_at = $3
WHERE organisation_id = $1 AND id = $2;

-- name: LockWorkOrder :one
SELECT id FROM work_orders WHERE organisation_id = $1 AND id = $2 FOR NO KEY UPDATE;

-- name: LockTaskWorkOrder :one
SELECT w.id FROM tasks t
JOIN work_orders w ON w.organisation_id = t.organisation_id AND w.id = t.work_order_id
WHERE t.organisation_id = $1 AND t.id = $2 FOR NO KEY UPDATE OF w;

-- name: LockWorkMemberships :many
SELECT id FROM memberships
WHERE organisation_id = $1 AND id = ANY(sqlc.arg(membership_ids)::bigint[])
ORDER BY id FOR NO KEY UPDATE;
