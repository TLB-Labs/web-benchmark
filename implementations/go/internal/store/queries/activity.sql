-- name: FindActivityPage :one
WITH visible_orders AS (
    SELECT w.id, w.project_id FROM work_orders w
    WHERE w.organisation_id = sqlc.arg(organisation_id)
      AND (sqlc.arg(all_work)::boolean OR w.id IN (
          SELECT owned.id FROM work_orders owned
          WHERE owned.organisation_id = sqlc.arg(organisation_id) AND owned.owner_membership_id = sqlc.arg(actor_id)::bigint
          UNION
          SELECT assigned.work_order_id FROM tasks assigned
          WHERE assigned.organisation_id = sqlc.arg(organisation_id) AND assigned.assignee_membership_id = sqlc.arg(actor_id)
      ))
), visible_projects AS (
    SELECT p.id, p.customer_id FROM projects p
    WHERE p.organisation_id = sqlc.arg(organisation_id)
        AND (sqlc.arg(all_work) OR p.id IN (SELECT project_id FROM visible_orders))
), matching AS NOT MATERIALIZED (
    SELECT a.id, a.occurred_at FROM activity_records a
    WHERE a.organisation_id = sqlc.arg(organisation_id)
      AND (sqlc.narg(record_type)::text IS NULL OR a.record_type = sqlc.narg(record_type))
      AND (sqlc.narg(record_id)::bigint IS NULL OR a.record_id = sqlc.narg(record_id))
      AND CASE
          WHEN a.record_type = 'report' THEN sqlc.arg(see_reports)::boolean AND a.record_id IN (
              SELECT r.id FROM reports r WHERE r.organisation_id = sqlc.arg(organisation_id)
                  AND r.requester_membership_id = sqlc.arg(actor_id))
          WHEN sqlc.arg(all_work) THEN a.record_type IN (
              'organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')
          ELSE CASE a.record_type
              WHEN 'organisation' THEN true
              WHEN 'membership' THEN true
              WHEN 'role' THEN true
              WHEN 'customer' THEN a.record_id IN (SELECT customer_id FROM visible_projects)
              WHEN 'project' THEN a.record_id IN (SELECT id FROM visible_projects)
              WHEN 'work_order' THEN a.record_id IN (SELECT id FROM visible_orders)
              WHEN 'task' THEN a.work_order_id IN (SELECT id FROM visible_orders)
              WHEN 'comment' THEN a.work_order_id IN (SELECT id FROM visible_orders)
              WHEN 'attachment' THEN CASE a.parent_type WHEN 'project' THEN a.parent_id IN (SELECT id FROM visible_projects)
                  ELSE a.work_order_id IN (SELECT id FROM visible_orders) END
              ELSE false
          END
      END
)
SELECT (SELECT count(*) FROM matching)::bigint AS total,
    ARRAY(SELECT id FROM matching ORDER BY occurred_at DESC, id::text COLLATE "C"
          LIMIT sqlc.arg(page_limit) OFFSET sqlc.arg(page_offset))::bigint[] AS page_ids;

-- name: GetActivityPage :many
SELECT sqlc.embed(a), u.name AS actor_name
FROM activity_records a
JOIN memberships m ON m.organisation_id = a.organisation_id AND m.id = a.actor_membership_id
JOIN users u ON u.id = m.user_id
WHERE a.organisation_id = $1 AND a.id = ANY(sqlc.arg(page_ids)::bigint[])
ORDER BY a.occurred_at DESC, a.id::text COLLATE "C";
