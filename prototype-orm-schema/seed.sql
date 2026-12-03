BEGIN;
-- Deliberately above 32 bits, with a valid second organisation and parent chain.
INSERT INTO organisations (id, name) VALUES (5000000001, 'First'), (5000000002, 'Second');
INSERT INTO memberships (id, organisation_id, invited_email)
VALUES (5100000001, 5000000001, 'first@example.test'), (5100000002, 5000000002, 'second@example.test');
INSERT INTO projects (id, organisation_id, title)
VALUES (5200000001, 5000000001, 'First project'), (5200000002, 5000000002, 'Second project');
INSERT INTO work_order_counters (organisation_id) VALUES (5000000001), (5000000002);
WITH allocated AS (
    UPDATE work_order_counters SET last_number = last_number + 1, updated_at = now()
    RETURNING organisation_id, last_number
)
INSERT INTO work_orders (id, organisation_id, project_id, owner_membership_id, number, title)
SELECT organisation_id + 300000000, organisation_id, organisation_id + 200000000,
       organisation_id + 100000000, last_number, 'Repair'
FROM allocated;
ALTER TABLE tasks ALTER COLUMN id RESTART WITH 5400000001;
ALTER TABLE comments ALTER COLUMN id RESTART WITH 5500000001;
ALTER TABLE attachments ALTER COLUMN id RESTART WITH 5600000001;
COMMIT;

BEGIN;
UPDATE work_order_counters SET last_number = last_number + 1 WHERE organisation_id = 5000000001;
ROLLBACK;
