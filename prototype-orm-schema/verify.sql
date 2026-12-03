DO $$
DECLARE
    task_key bigint;
BEGIN
    SELECT id INTO STRICT task_key FROM tasks
    WHERE title = 'Inspect' AND organisation_id = 5000000001 AND work_order_id = 5300000001;
    ASSERT task_key > 2147483647, 'generated task bigint';
    ASSERT EXISTS (SELECT FROM comments WHERE id > 2147483647 AND organisation_id = 5000000001
                   AND task_id = task_key AND work_order_id IS NULL AND body = 'Task note'), 'typed task comment';
    ASSERT EXISTS (SELECT FROM comments WHERE id > 2147483647 AND organisation_id = 5000000001
                   AND work_order_id = 5300000001 AND task_id IS NULL AND body = 'Work order note'), 'typed work order comment';
    ASSERT EXISTS (SELECT FROM attachments WHERE id > 2147483647 AND organisation_id = 5000000001
                   AND task_id = task_key AND work_order_id IS NULL AND project_id IS NULL
                   AND object_key = 'task-file'), 'typed task attachment';
    ASSERT (SELECT last_number FROM work_order_counters WHERE organisation_id = 5000000001) = 1,
           'counter rollback';
    ASSERT EXISTS (SELECT FROM tasks WHERE id = task_key
                   AND created_at = '2026-12-03 12:34:56.123456+00'), 'timestamp precision';

    BEGIN
        INSERT INTO tasks (organisation_id, work_order_id, title) VALUES (5000000001, 5300000002, 'Cross organisation');
        RAISE EXCEPTION 'cross-organisation parent accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;

    BEGIN
        INSERT INTO comments (organisation_id, author_membership_id, body)
        VALUES (5000000001, 5100000001, 'Parent missing');
        RAISE EXCEPTION 'parentless comment accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;

    BEGIN
        INSERT INTO attachments (organisation_id, uploader_membership_id, work_order_id, task_id, object_key)
        VALUES (5000000001, 5100000001, 5300000001, task_key, 'two-parents');
        RAISE EXCEPTION 'two-parent attachment accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
END
$$;
SELECT 'PASS PostgreSQL bigint, UTC microseconds, counter rollback, typed parents and integrity' AS result;
