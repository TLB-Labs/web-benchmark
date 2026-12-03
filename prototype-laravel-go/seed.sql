INSERT INTO organisations (id, name, currency, time_zone)
VALUES (10, 'Prototype organisation', 'GBP', 'UTC'), (20, 'Other organisation', 'GBP', 'UTC');

INSERT INTO users (id, name, email, password_hash)
VALUES (100, 'Prototype user', 'one@example.invalid', 'unused'),
       (101, 'Other user', 'two@example.invalid', 'unused');

INSERT INTO roles (id, organisation_id, name) VALUES (10, 10, 'Viewer');

INSERT INTO memberships (id, organisation_id, user_id, role_id, state)
VALUES (100, 10, 100, 10, 'active'), (101, 10, 101, 10, 'active');

INSERT INTO work_order_counters (organisation_id) VALUES (10);
ALTER SEQUENCE customers_id_seq RESTART WITH 4294967301;

INSERT INTO reports (id, organisation_id, requester_membership_id, idempotency_key, from_date, to_date, time_zone)
SELECT id, 10, 100, gen_random_uuid(), DATE '2026-12-01', DATE '2026-12-02', 'UTC'
FROM generate_series(1, 8) AS id;
