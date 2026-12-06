-- name: Dashboard :one
WITH active_customers AS (
    SELECT c.id FROM customers c WHERE c.organisation_id = sqlc.arg(organisation_id) AND state = 'active'
), active_projects AS (
    SELECT p.id, p.customer_id FROM projects p
    WHERE p.organisation_id = sqlc.arg(organisation_id) AND p.state = 'active'
        AND customer_id IN (SELECT id FROM active_customers)
), visible_orders AS (
    SELECT w.id, w.project_id, w.state, w.due_date FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id) AND w.project_id IN (SELECT id FROM active_projects)
      AND (sqlc.arg(all_work)::boolean OR w.id IN (
          SELECT owned.id FROM work_orders owned
          WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
          UNION
          SELECT assigned.work_order_id FROM tasks assigned
          WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
      ))
), visible_projects AS (
    SELECT id, customer_id FROM active_projects
    WHERE sqlc.arg(all_work)::boolean OR id IN (SELECT project_id FROM visible_orders)
), orders AS (
    SELECT count(*) FILTER (WHERE state = 'draft') AS draft,
        count(*) FILTER (WHERE state = 'approved') AS approved,
        count(*) FILTER (WHERE state = 'in_progress') AS in_progress,
        count(*) FILTER (WHERE state = 'completed') AS completed,
        count(*) FILTER (WHERE state = 'closed') AS closed,
        count(*) FILTER (WHERE state = 'cancelled') AS cancelled,
        count(*) FILTER (WHERE state IN ('draft', 'approved', 'in_progress')
            AND due_date < sqlc.arg(today)::date) AS overdue
    FROM visible_orders
), task_totals AS (
    SELECT count(*) FILTER (WHERE state = 'to_do') AS to_do,
        count(*) FILTER (WHERE state = 'in_progress') AS in_progress,
        count(*) FILTER (WHERE state = 'blocked') AS blocked,
        count(*) FILTER (WHERE state = 'done') AS done,
        count(*) FILTER (WHERE state = 'cancelled') AS cancelled
    FROM tasks t WHERE t.organisation_id = sqlc.arg(organisation_id)
        AND work_order_id IN (SELECT id FROM visible_orders)
)
SELECT (SELECT count(*) FROM active_customers c
        WHERE sqlc.arg(all_work)::boolean OR c.id IN (SELECT customer_id FROM visible_projects))::bigint AS customers,
    (SELECT count(*) FROM visible_projects)::bigint AS projects,
    orders.draft, orders.approved, orders.in_progress, orders.completed, orders.closed, orders.cancelled, orders.overdue,
    task_totals.to_do, task_totals.in_progress AS tasks_in_progress, task_totals.blocked,
    task_totals.done, task_totals.cancelled AS tasks_cancelled
FROM orders CROSS JOIN task_totals;
