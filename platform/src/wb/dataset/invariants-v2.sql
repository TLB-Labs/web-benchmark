WITH in_progress AS (
    SELECT w.organisation_id,
        bool_and(t.state IN ('done', 'cancelled')) AND bool_or(t.state = 'done') AS ready,
        bool_or(t.state = 'blocked') AS blocked,
        bool_or(t.state = 'in_progress') AS running
    FROM work_orders w JOIN tasks t ON (t.organisation_id, t.work_order_id) = (w.organisation_id, w.id)
    WHERE w.state = 'in_progress'
    GROUP BY w.id
)
SELECT 'in-progress completion, unblock or finish stock'
WHERE EXISTS (
    SELECT 1 FROM in_progress GROUP BY organisation_id
    -- Largest remainder at 20/20/60, with ties going to completion first.
    HAVING count(*) FILTER (WHERE ready) <> (count(*) + 3) / 5
        OR count(*) FILTER (WHERE blocked) <> (count(*) + 1) / 5
        OR count(*) FILTER (WHERE running) + count(*) FILTER (WHERE blocked)
           + count(*) FILTER (WHERE ready) <> count(*)
);

WITH tight_projects AS (
    SELECT p.id, p.organisation_id, p.state, p.budget_minor
    FROM projects p JOIN work_order_counters c USING (organisation_id)
    WHERE p.budget_minor < 500000::bigint * c.last_number
), estimates AS (
    SELECT w.id, w.project_id, w.state, w.approved_at,
        sum((t.estimated_minutes::bigint * t.hourly_rate_minor + 30) / 60) AS at_approval,
        coalesce(sum((t.estimated_minutes::bigint * t.hourly_rate_minor + 30) / 60)
            FILTER (WHERE t.state <> 'cancelled'), 0) AS retained
    FROM tight_projects p
    JOIN work_orders w ON (w.organisation_id, w.project_id) = (p.organisation_id, p.id)
    JOIN tasks t ON (t.organisation_id, t.work_order_id) = (w.organisation_id, w.id)
    GROUP BY w.id
), approvals AS (
    SELECT project_id, at_approval + coalesce(sum(retained) OVER (
        PARTITION BY project_id ORDER BY approved_at, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
    ), 0) AS historical_commitment
    FROM estimates WHERE approved_at IS NOT NULL
), headroom AS (
    SELECT p.id, p.organisation_id, p.state, p.budget_minor - coalesce(sum(e.retained)
        FILTER (WHERE e.approved_at IS NOT NULL), 0) AS available
    FROM tight_projects p LEFT JOIN estimates e ON e.project_id = p.id
    GROUP BY p.id, p.organisation_id, p.state, p.budget_minor
), ranked_drafts AS (
    SELECT project_id, retained,
        row_number() OVER (PARTITION BY project_id ORDER BY retained DESC, id DESC) AS rank
    FROM estimates WHERE state = 'draft'
)
SELECT 'budget-conflict stock or historical approval headroom'
WHERE EXISTS (
    SELECT 1 FROM organisations o
    WHERE NOT EXISTS (SELECT 1 FROM tight_projects p WHERE p.organisation_id = o.id)
) OR EXISTS (
    SELECT 1 FROM approvals a JOIN tight_projects p ON p.id = a.project_id
    WHERE a.historical_commitment > p.budget_minor
) OR EXISTS (
    SELECT 1 FROM headroom h LEFT JOIN ranked_drafts d ON d.project_id = h.id AND d.rank <= 2
    GROUP BY h.id, h.state, h.available
    HAVING h.state <> 'active' OR count(d.rank) <> 2 OR min(d.retained) <= 0
        OR max(d.retained) > h.available OR sum(d.retained) <= h.available
);

SELECT 'historical assignment notifications for Viewers'
WHERE EXISTS (
    SELECT 1 FROM organisations o
    WHERE NOT EXISTS (
        SELECT 1 FROM memberships m
        JOIN roles r ON (r.organisation_id, r.id) = (m.organisation_id, m.role_id)
        JOIN notifications n ON (n.organisation_id, n.recipient_membership_id) = (m.organisation_id, m.id)
        JOIN notification_events e ON (e.organisation_id, e.notification_id) = (n.organisation_id, n.id)
        WHERE m.organisation_id = o.id AND m.state = 'active' AND r.name = 'Viewer'
            AND n.read_at IS NULL AND e.event = 'task_assigned'
            AND EXISTS (
                SELECT 1 FROM activity_records a
                WHERE (a.organisation_id, a.record_id, a.actor_membership_id, a.occurred_at) =
                    (e.organisation_id, e.record_id, n.actor_membership_id, n.event_at)
                    AND a.record_type = 'task' AND a.action = 'updated'
                    AND a.after_values->>'assigneeId' = m.id::text
            )
    )
);
