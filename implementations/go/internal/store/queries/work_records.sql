-- Customer and project visibility follows any visible descendant work order.
-- name: GetVisibleCustomer :one
SELECT c.*
FROM customers c
WHERE c.organisation_id = sqlc.arg(organisation_id) AND c.id = sqlc.arg(id) AND (sqlc.arg(all_work)::boolean OR c.id IN (
    SELECT p.customer_id FROM work_orders w
    JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
));

-- name: ListCustomers :many
SELECT sqlc.embed(c)
FROM customers c
WHERE c.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR c.id IN (
    SELECT p.customer_id FROM work_orders w
    JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
))
    AND (sqlc.arg(state_filter)::text = 'all' OR c.state = sqlc.arg(state_filter))
    AND (sqlc.narg(search)::text IS NULL OR
        translate(c.name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE sqlc.narg(search))
ORDER BY c.created_at DESC, c.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountCustomers :one
SELECT count(*)
FROM customers c
WHERE c.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR c.id IN (
    SELECT p.customer_id FROM work_orders w
    JOIN projects p ON p.organisation_id = w.organisation_id AND p.id = w.project_id
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
))
    AND (sqlc.arg(state_filter)::text = 'all' OR c.state = sqlc.arg(state_filter))
    AND (sqlc.narg(search)::text IS NULL OR
        translate(c.name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE sqlc.narg(search));

-- name: GetVisibleProject :one
SELECT sqlc.embed(p), c.name AS customer_name, c.state AS customer_state
FROM projects p
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE p.organisation_id = sqlc.arg(organisation_id) AND p.id = sqlc.arg(id) AND (sqlc.arg(all_work)::boolean OR p.id IN (
    SELECT w.project_id FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
));

-- name: ListProjects :many
SELECT sqlc.embed(p), c.name AS customer_name
FROM projects p
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE p.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR p.id IN (
    SELECT w.project_id FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
))
    AND (sqlc.arg(state_filter)::text = 'all' OR p.state = sqlc.arg(state_filter))
    AND (sqlc.narg(customer_filter)::bigint IS NULL OR p.customer_id = sqlc.narg(customer_filter))
ORDER BY p.created_at DESC, p.id::text COLLATE "C"
LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset);

-- name: CountProjects :one
SELECT count(*)
FROM projects p
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE p.organisation_id = sqlc.arg(organisation_id) AND (sqlc.arg(all_work)::boolean OR p.id IN (
    SELECT w.project_id FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.id IN (
        SELECT owned.id FROM work_orders owned
        WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
        UNION
        SELECT assigned.work_order_id FROM tasks assigned
        WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
    )
))
    AND (sqlc.arg(state_filter)::text = 'all' OR p.state = sqlc.arg(state_filter))
    AND (sqlc.narg(customer_filter)::bigint IS NULL OR p.customer_id = sqlc.narg(customer_filter));

-- name: GetProjectRollup :one
WITH visible_orders AS (
    SELECT w.id, w.organisation_id, w.state, w.approved_at FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.project_id = sqlc.arg(project_id)
        AND (sqlc.arg(all_work)::boolean OR w.id IN (
            SELECT owned.id FROM work_orders owned
            WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
            UNION
            SELECT assigned.work_order_id FROM tasks assigned
            WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
        ))
), work_order_counts AS (
    SELECT count(*) FILTER (WHERE state = 'draft') AS draft,
        count(*) FILTER (WHERE state = 'approved') AS approved,
        count(*) FILTER (WHERE state = 'in_progress') AS in_progress,
        count(*) FILTER (WHERE state = 'completed') AS completed,
        count(*) FILTER (WHERE state = 'closed') AS closed,
        count(*) FILTER (WHERE state = 'cancelled') AS cancelled
    FROM visible_orders
), task_totals AS (
    SELECT
        COALESCE(sum((t.estimated_minutes * t.hourly_rate_minor + 30) / 60) FILTER (WHERE w.approved_at IS NOT NULL AND t.state <> 'cancelled'), 0) AS committed,
        COALESCE(sum((t.actual_minutes * t.hourly_rate_minor + 30) / 60) FILTER (WHERE t.state = 'done'), 0)::text AS actual,
        count(*) FILTER (WHERE w.approved_at IS NOT NULL AND t.state <> 'cancelled') AS eligible,
        count(*) FILTER (WHERE w.approved_at IS NOT NULL AND t.state = 'done') AS done
    FROM visible_orders w JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id
)
SELECT work_order_counts.*, committed::text AS committed, actual,
    (sqlc.arg(budget_minor)::bigint - committed)::text AS remaining, eligible, done
FROM work_order_counts CROSS JOIN task_totals;

-- name: CreateCustomer :one
INSERT INTO customers (organisation_id, name, contact_name, email, phone, postal_address, notes, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateCustomer :one
UPDATE customers SET name = $3, contact_name = $4, email = $5, phone = $6, postal_address = $7, notes = $8,
    state = $9, version = version + 1, updated_at = $10
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: LockCustomer :one
SELECT id FROM customers WHERE organisation_id = $1 AND id = $2 FOR NO KEY UPDATE;

-- name: ShareCustomer :one
SELECT id FROM customers WHERE organisation_id = $1 AND id = $2 FOR SHARE;

-- name: ShareProjectCustomer :one
SELECT c.id FROM projects p
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE p.organisation_id = $1 AND p.id = $2 FOR SHARE OF c;

-- name: CustomerHasActiveProjects :one
SELECT EXISTS (SELECT 1 FROM projects WHERE organisation_id = $1 AND customer_id = $2 AND state = 'active');

-- name: CreateProject :one
INSERT INTO projects (organisation_id, customer_id, name, description, budget_minor, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, sqlc.arg(command_time), sqlc.arg(command_time))
RETURNING *;

-- name: UpdateProject :one
UPDATE projects SET name = $3, description = $4, budget_minor = $5, state = $6,
    version = version + 1, updated_at = $7
WHERE organisation_id = $1 AND id = $2 RETURNING *;

-- name: ProjectHasUnfinishedWork :one
SELECT EXISTS (
    SELECT 1 FROM work_orders WHERE organisation_id = $1 AND project_id = $2 AND state NOT IN ('closed', 'cancelled')
);

-- name: LockProject :one
SELECT p.budget_minor, p.state AS project_state, c.state AS customer_state
FROM projects p
JOIN customers c ON c.organisation_id = p.organisation_id AND c.id = p.customer_id
WHERE p.organisation_id = $1 AND p.id = $2 FOR NO KEY UPDATE OF p;

-- Include the draft under approval, or a task's value delta during edits.
-- This guard uses the full committed value, independently of actor visibility.
-- name: ProjectBudgetExceeded :one
SELECT COALESCE(sum((t.estimated_minutes * t.hourly_rate_minor + 30) / 60), 0) + sqlc.arg(value_delta)::bigint > sqlc.arg(budget_minor)::bigint AS exceeded
FROM work_orders w JOIN tasks t ON t.organisation_id = w.organisation_id AND t.work_order_id = w.id
WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.project_id = sqlc.arg(project_id)
    AND (w.approved_at IS NOT NULL OR w.id = sqlc.narg(approving_id)::bigint)
    AND t.state <> 'cancelled';
