use laravel::{Result, db};

pub async fn migrate(tx: &mut db::AnyTransaction<'_>) -> Result<()> {
    db::query!(
        tx,
        "ALTER TABLE jobs ADD COLUMN effect_committed boolean NOT NULL DEFAULT false"
    )
    .statement()
    .await?;
    db::query!(
        tx,
        "CREATE UNIQUE INDEX jobs_payload_id ON jobs ((payload::jsonb ->> 'id'))"
    )
    .statement()
    .await?;

    db::query!(
        tx,
        "ALTER TABLE failed_jobs ADD COLUMN report_settled boolean NOT NULL DEFAULT false"
    )
    .statement()
    .await?;
    db::query!(
        tx,
        "CREATE INDEX pending_report_failures ON failed_jobs (id)
                    WHERE queue = 'reports' AND NOT report_settled"
    )
    .statement()
    .await?;

    // Laravel removes terminal reservations before writing its separate failure record.
    // The trigger runs in the reservation delete transaction and sees the actual deleted row.
    db::query!(tx, "CREATE SCHEMA laravel_queue")
        .statement()
        .await?;
    db::query!(
        tx,
        r"
        CREATE FUNCTION laravel_queue.preserve_terminal_failure() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO public.failed_jobs (job_id, connection, queue, payload, error, failed_at)
            VALUES (OLD.payload::jsonb ->> 'id', 'database', OLD.queue, OLD.payload,
                    'Job exhausted its attempts', statement_timestamp());
            RETURN NULL;
        END;
        $$
    "
    )
    .statement()
    .await?;
    db::query!(
        tx,
        "
        CREATE TRIGGER preserve_terminal_queue_failure AFTER DELETE ON jobs
        FOR EACH ROW WHEN (OLD.attempts >= 3 AND NOT OLD.effect_committed
            AND OLD.queue IN ('notifications', 'file-deletions', 'reports'))
        EXECUTE FUNCTION laravel_queue.preserve_terminal_failure()
    "
    )
    .statement()
    .await?;
    Ok(())
}
