-- Each query emits a diagnostic only when seeded rows violate a business invariant.
SELECT 'work order counters or gap-free numbers'
WHERE EXISTS (
    SELECT 1 FROM organisations o
    LEFT JOIN work_orders w ON w.organisation_id = o.id
    LEFT JOIN work_order_counters c ON c.organisation_id = o.id
    GROUP BY o.id, c.last_number
    HAVING count(w.id) = 0 OR min(w.number) <> 1 OR max(w.number) <> count(w.id)
        OR c.last_number IS DISTINCT FROM max(w.number)
);

WITH grants AS (
    SELECT m.id, m.organisation_id, m.role_id, m.state, array_agg(p.name) AS permissions
    FROM memberships m JOIN role_permissions rp ON (rp.organisation_id, rp.role_id) = (m.organisation_id, m.role_id)
    JOIN permissions p ON p.id = rp.permission_id
    GROUP BY m.id
)
SELECT 'owner or assignee eligibility'
WHERE EXISTS (
    SELECT 1 FROM work_orders w LEFT JOIN grants g ON (g.organisation_id, g.id) = (w.organisation_id, w.owner_membership_id)
    WHERE g.id IS NULL OR NOT 'own_work_orders' = ANY(g.permissions)
        OR g.state <> 'active' AND (g.state <> 'suspended' OR w.state NOT IN ('closed', 'cancelled'))
) OR EXISTS (
    SELECT 1 FROM tasks t LEFT JOIN grants g ON (g.organisation_id, g.id) = (t.organisation_id, t.assignee_membership_id)
    WHERE t.assignee_membership_id IS NOT NULL AND
        (g.id IS NULL OR (
            NOT 'be_assigned_tasks' = ANY(g.permissions)
            AND NOT (:'revision_two'::boolean AND g.state = 'active' AND t.state = 'done' AND EXISTS (
                SELECT 1 FROM activity_records a
                JOIN role_permissions rp ON rp.organisation_id = a.organisation_id
                    AND rp.role_id::text = a.before_values->>'roleId'
                JOIN permissions p ON p.id = rp.permission_id AND p.name = 'be_assigned_tasks'
                JOIN work_orders w ON (w.organisation_id, w.id) = (t.organisation_id, t.work_order_id)
                WHERE a.organisation_id = t.organisation_id AND a.record_type = 'membership'
                    AND a.record_id = g.id AND a.action = 'updated'
                    AND a.after_values->>'roleId' = g.role_id::text
                    AND w.state = 'closed' AND w.closed_at < a.occurred_at
            ))
         )
         OR g.state <> 'active' AND (g.state <> 'suspended' OR t.state NOT IN ('done', 'cancelled')))
);

SELECT 'overlapping unfinished schedules'
WHERE EXISTS (
    SELECT 1 FROM (
        SELECT scheduled_start, max(scheduled_end) OVER (
            PARTITION BY organisation_id, assignee_membership_id ORDER BY scheduled_start, id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS prior_end
        FROM tasks WHERE scheduled_start IS NOT NULL AND state NOT IN ('done', 'cancelled')
    ) schedules WHERE scheduled_start < prior_end
);

SELECT 'project budget exceeded'
WHERE EXISTS (
    SELECT 1 FROM projects p JOIN work_orders w ON (p.organisation_id, p.id) = (w.organisation_id, w.project_id)
    JOIN tasks t ON (t.organisation_id, t.work_order_id) = (w.organisation_id, w.id)
    WHERE w.approved_at IS NOT NULL AND t.state <> 'cancelled'
    GROUP BY p.id
    HAVING sum((t.estimated_minutes::bigint * t.hourly_rate_minor + 30) / 60) > p.budget_minor
);

SELECT 'hierarchy, archive or empty baseline'
WHERE EXISTS (
    SELECT 1 FROM customers c
    LEFT JOIN projects p ON (c.organisation_id, c.id) = (p.organisation_id, p.customer_id)
    WHERE p.id IS NULL OR (c.state = 'archived' AND p.state <> 'archived')
) OR EXISTS (
    SELECT 1 FROM projects p
    LEFT JOIN work_orders w ON (p.organisation_id, p.id) = (w.organisation_id, w.project_id)
    WHERE w.id IS NULL OR (p.state = 'archived' AND w.state NOT IN ('closed', 'cancelled'))
);

SELECT 'work order task states or positions'
WHERE EXISTS (
    SELECT 1 FROM work_orders w
    LEFT JOIN tasks t ON (t.organisation_id, t.work_order_id) = (w.organisation_id, w.id)
    GROUP BY w.id
    HAVING count(t.id) NOT BETWEEN 2 AND 7 OR min(t.position) <> 1 OR max(t.position) <> count(t.id)
        OR count(DISTINCT t.position) <> count(t.id)
        OR (w.state IN ('draft', 'approved') AND bool_or(t.state <> 'to_do'))
        OR (w.state IN ('completed', 'closed') AND
            (bool_or(t.state NOT IN ('done', 'cancelled')) OR NOT bool_or(t.state = 'done')))
        OR (w.state = 'in_progress' AND NOT bool_or(t.state IN ('in_progress', 'blocked', 'done')))
        OR (w.state = 'cancelled' AND bool_or(t.state NOT IN ('done', 'cancelled')))
);

WITH changes AS (
    SELECT organisation_id, work_order_id, count(DISTINCT occurred_at) AS version,
        min(occurred_at) FILTER (WHERE record_type = 'work_order' AND action = 'approved') AS first_approval,
        min(occurred_at) FILTER (WHERE record_type = 'work_order' AND action = 'signed_off') AS closed,
        min(occurred_at) AS created, max(occurred_at) AS updated
    FROM activity_records
    WHERE record_type IN ('work_order', 'task')
    GROUP BY organisation_id, work_order_id
)
SELECT 'work order versions or lifecycle timestamps'
WHERE EXISTS (
    SELECT 1 FROM work_orders w LEFT JOIN changes a ON (a.organisation_id, a.work_order_id) = (w.organisation_id, w.id)
    WHERE (w.version, w.approved_at, w.closed_at, w.created_at, w.updated_at)
        IS DISTINCT FROM (a.version, a.first_approval, a.closed, a.created, a.updated)
);

WITH versions AS (
    SELECT id, 'organisation' AS kind, id AS org, version, created_at, updated_at FROM organisations
    UNION ALL SELECT id, 'role', organisation_id, version, created_at, updated_at FROM roles
    UNION ALL SELECT id, 'membership', organisation_id, version, created_at, updated_at FROM memberships
    UNION ALL SELECT id, 'customer', organisation_id, version, created_at, updated_at FROM customers
    UNION ALL SELECT id, 'project', organisation_id, version, created_at, updated_at FROM projects
    UNION ALL SELECT id, 'task', organisation_id, version, created_at, updated_at FROM tasks
    UNION ALL SELECT id, 'comment', organisation_id, version, created_at, updated_at FROM comments
), changes AS (
    SELECT organisation_id, record_type, record_id, count(*) AS version,
        min(occurred_at) AS created, max(occurred_at) AS updated
    FROM activity_records WHERE record_type NOT IN ('work_order', 'attachment')
    GROUP BY organisation_id, record_type, record_id
)
SELECT 'versions or timestamps of organisation-owned records'
WHERE EXISTS (
    SELECT 1 FROM versions v FULL JOIN changes a
        ON (v.org, v.kind, v.id) = (a.organisation_id, a.record_type, a.record_id)
    WHERE (v.version, v.created_at, v.updated_at) IS DISTINCT FROM (a.version, a.created, a.updated)
);

SELECT 'unregistered invitations or active Administrator'
WHERE EXISTS (
    SELECT 1 FROM memberships m JOIN users u ON u.email = m.invited_email
) OR EXISTS (
    SELECT 1 FROM organisations o WHERE NOT EXISTS (
        SELECT 1 FROM memberships m JOIN roles r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
        WHERE m.organisation_id = o.id AND m.state = 'active' AND r.is_administrator
    )
);

SELECT 'activity ancestry'
WHERE EXISTS (
    SELECT 1 FROM activity_records a
    LEFT JOIN work_orders w ON (w.organisation_id, w.id) = (a.organisation_id, a.work_order_id)
    LEFT JOIN tasks t ON (t.organisation_id, t.id) = (a.organisation_id, a.parent_id) AND a.parent_type = 'task'
    LEFT JOIN projects p ON (p.organisation_id, p.id) = (a.organisation_id, a.parent_id) AND a.parent_type = 'project'
    WHERE (a.work_order_id IS NOT NULL AND w.id IS NULL)
        OR (a.parent_type = 'task' AND (t.id IS NULL OR t.work_order_id IS DISTINCT FROM a.work_order_id))
        OR (a.parent_type = 'work_order' AND a.parent_id IS DISTINCT FROM a.work_order_id)
        OR (a.parent_type = 'project' AND p.id IS NULL)
);

SELECT 'notification event positions, actors or references'
WHERE EXISTS (
    SELECT 1 FROM notifications n LEFT JOIN notification_events e
        ON (e.organisation_id, e.notification_id) = (n.organisation_id, n.id)
    JOIN memberships r ON (r.organisation_id, r.id) = (n.organisation_id, n.recipient_membership_id)
    JOIN memberships a ON (a.organisation_id, a.id) = (n.organisation_id, n.actor_membership_id)
    LEFT JOIN work_orders w ON (w.organisation_id, w.number) = (n.organisation_id, e.work_order_number)
    LEFT JOIN tasks t ON (t.organisation_id, t.id) = (n.organisation_id, e.record_id) AND e.record_type = 'task'
    LEFT JOIN comments c ON (c.organisation_id, c.id) = (n.organisation_id, e.record_id) AND e.record_type = 'comment'
    LEFT JOIN tasks ct ON (ct.organisation_id, ct.id) = (c.organisation_id, c.task_id)
    WHERE e.position IS NULL OR e.position <> 1 OR r.id = a.id OR r.state <> 'active' OR a.state <> 'active'
        OR w.id IS NULL OR e.work_order_title IS DISTINCT FROM w.title OR e.created_at <> n.event_at
        OR (n.read_at IS NOT NULL AND n.read_at < n.event_at)
        OR CASE e.event
            WHEN 'task_assigned' THEN e.record_type <> 'task' OR t.id IS NULL OR t.work_order_id <> w.id
                OR t.assignee_membership_id IS DISTINCT FROM r.id OR e.task_title IS DISTINCT FROM t.title
            WHEN 'comment_added' THEN e.record_type <> 'comment' OR c.id IS NULL
                OR coalesce(c.work_order_id, ct.work_order_id) <> w.id OR c.author_membership_id <> a.id
                OR w.owner_membership_id <> r.id OR e.task_title IS DISTINCT FROM ct.title
            WHEN 'work_order_completed' THEN e.record_type <> 'work_order' OR e.record_id <> w.id
                OR e.task_title IS NOT NULL
            ELSE e.event NOT IN ('work_order_approved', 'work_order_cancelled')
                OR e.record_type <> 'work_order' OR e.record_id <> w.id OR w.owner_membership_id <> r.id
                OR e.task_title IS NOT NULL
        END
);

WITH completed AS (
    SELECT organisation_id, record_id, actor_membership_id, occurred_at
    FROM activity_records WHERE record_type = 'work_order' AND action = 'completed'
), eligible AS (
    SELECT m.organisation_id, m.id
    FROM memberships m JOIN role_permissions rp ON (rp.organisation_id, rp.role_id) = (m.organisation_id, m.role_id)
    JOIN permissions p ON p.id = rp.permission_id
    WHERE m.state = 'active' AND p.name IN ('see_all_work', 'sign_off_work_orders')
    GROUP BY m.id HAVING count(*) = 2
), actual AS (
    SELECT n.organisation_id, e.record_id, n.actor_membership_id, n.recipient_membership_id, n.event_at
    FROM notifications n JOIN notification_events e ON (n.organisation_id, n.id) = (e.organisation_id, e.notification_id)
    WHERE e.event = 'work_order_completed'
)
SELECT 'completion notification fan-out or actor eligibility'
WHERE EXISTS (
    SELECT 1 FROM completed c LEFT JOIN eligible a ON (a.organisation_id, a.id) = (c.organisation_id, c.actor_membership_id)
    WHERE a.id IS NULL
) OR EXISTS (
    SELECT 1 FROM (
        SELECT c.organisation_id, c.record_id, c.actor_membership_id, r.id AS recipient, c.occurred_at
        FROM completed c JOIN eligible r ON r.organisation_id = c.organisation_id AND r.id <> c.actor_membership_id
    ) expected FULL JOIN actual a
        ON (a.organisation_id, a.record_id, a.actor_membership_id, a.recipient_membership_id, a.event_at) =
            (expected.organisation_id, expected.record_id, expected.actor_membership_id, expected.recipient, expected.occurred_at)
    WHERE expected.recipient IS NULL OR a.recipient_membership_id IS NULL
);

WITH orders AS (SELECT organisation_id, count(*) AS total FROM work_orders GROUP BY organisation_id),
counts AS (
    SELECT n.organisation_id, count(*) AS total,
        count(*) FILTER (WHERE e.event = 'task_assigned') AS assigned,
        count(*) FILTER (WHERE e.event NOT IN ('task_assigned', 'work_order_completed')) AS other,
        count(*) FILTER (WHERE n.read_at IS NULL) AS unread,
        min(n.event_at) FILTER (WHERE n.read_at IS NULL) AS oldest_unread,
        max(n.event_at) FILTER (WHERE n.read_at IS NOT NULL) AS newest_read
    FROM notifications n JOIN notification_events e ON (n.organisation_id, n.id) = (e.organisation_id, e.notification_id)
    GROUP BY n.organisation_id
)
SELECT 'assignment or other notification count or unread distribution'
WHERE EXISTS (
    SELECT 1 FROM orders o LEFT JOIN counts c USING (organisation_id)
    WHERE c.assigned IS DISTINCT FROM 3 * o.total OR c.other IS DISTINCT FROM o.total
        OR c.unread <> (c.total + 2) / 5 OR c.oldest_unread < c.newest_read
);

WITH orders AS (
    SELECT organisation_id, count(*) AS total, count(*) FILTER (WHERE state = 'draft') AS draft,
        count(*) FILTER (WHERE state = 'approved') AS approved,
        count(*) FILTER (WHERE state = 'in_progress') AS in_progress,
        count(*) FILTER (WHERE state = 'completed') AS completed,
        count(*) FILTER (WHERE state = 'closed') AS closed,
        count(*) FILTER (WHERE state = 'cancelled') AS cancelled
    FROM work_orders GROUP BY organisation_id
), activity AS (
    SELECT organisation_id, count(*) AS total FROM activity_records GROUP BY organisation_id
), task_totals AS (
    SELECT organisation_id, count(*) AS total FROM tasks GROUP BY organisation_id
)
SELECT 'work order lifecycle, task or activity distributions'
WHERE EXISTS (
    SELECT 1 FROM orders o
    LEFT JOIN activity a USING (organisation_id)
    LEFT JOIN task_totals t USING (organisation_id)
    WHERE a.total IS DISTINCT FROM 20 * o.total OR t.total IS DISTINCT FROM 4 * o.total
        OR 100 * o.draft <> 7 * o.total OR 100 * o.approved <> 8 * o.total
        OR 100 * o.in_progress <> 18 * o.total OR 100 * o.completed <> 7 * o.total
        OR 100 * o.closed <> 55 * o.total OR 100 * o.cancelled <> 5 * o.total
);
