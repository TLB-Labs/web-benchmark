mod csv;

use loco_rs::app::AppContext;
use sea_orm::{
    ActiveModelTrait, ColumnTrait, DatabaseTransaction, EntityTrait, QueryFilter, QuerySelect, Set,
    TransactionTrait,
};
use serde::{Deserialize, Serialize};
use tokio::time::{Instant, timeout_at};

use crate::{
    directory,
    jobs::{self, ATTEMPT_LIMIT, MAX_ATTEMPTS},
    models::report,
    notifications, objects,
    problem::{Problem, Result},
    repository,
};

pub const MEDIA_TYPE: &str = "text/csv; charset=utf-8";

#[derive(Serialize, Deserialize)]
pub struct ReportJob {
    pub organisation: i64,
    pub report: i64,
}

enum Outcome {
    Ready(String),
    Ineligible,
    Exhausted,
}

pub async fn perform(ctx: &AppContext, job: ReportJob) -> Result<()> {
    let deadline = Instant::now() + ATTEMPT_LIMIT;
    let start = ctx.db.begin().await?;
    jobs::bound_transaction(&start, deadline).await?;
    let row = locked(&start, &job).await?;
    match row.state.as_str() {
        "ready" | "failed" => {
            start.commit().await?;
            return if row.failure_code.as_deref() == Some("generation_failed") {
                Err(Problem::internal("report attempt budget exhausted"))
            } else {
                Ok(())
            };
        }
        _ if row.attempt_number >= MAX_ATTEMPTS => {
            publish(&start, row, Outcome::Exhausted).await?;
            start.commit().await?;
            return Err(Problem::internal("report attempt budget exhausted"));
        }
        _ => {}
    }
    let mut active: report::ActiveModel = row.clone().into();
    active.state = Set("running".into());
    active.attempt_number = Set(row.attempt_number + 1);
    active.updated_at = Set(repository::command_time());
    let row = active.update(&start).await?;
    start.commit().await?;

    let result = timeout_at(deadline, async {
        let outcome = generate(ctx, &row, deadline).await?;
        let tx = ctx.db.begin().await?;
        jobs::bound_transaction(&tx, deadline).await?;
        let current = locked(&tx, &job).await?;
        if current.state == "running" && current.attempt_number == row.attempt_number {
            publish(&tx, current, outcome).await?;
        }
        tx.commit().await?;
        Ok::<(), Problem>(())
    })
    .await;
    if let Ok(Ok(())) = result {
        return Ok(());
    }
    if row.attempt_number == MAX_ATTEMPTS {
        let tx = ctx.db.begin().await?;
        jobs::bound_transaction(&tx, Instant::now() + ATTEMPT_LIMIT).await?;
        let current = locked(&tx, &job).await?;
        if current.state == "running" && current.attempt_number == row.attempt_number {
            publish(&tx, current, Outcome::Exhausted).await?;
        }
        let already_published = current_terminal_success(&tx, &job).await?;
        tx.commit().await?;
        if already_published {
            return Ok(());
        }
    }
    Err(Problem::internal("generate report"))
}

async fn current_terminal_success(tx: &DatabaseTransaction, job: &ReportJob) -> Result<bool> {
    let row = locked(tx, job).await?;
    Ok(row.state == "ready" || row.failure_code.as_deref() == Some("requester_ineligible"))
}

async fn locked(tx: &DatabaseTransaction, job: &ReportJob) -> Result<report::Model> {
    report::Entity::find_by_id(job.report)
        .filter(report::Column::OrganisationId.eq(job.organisation))
        .lock_exclusive()
        .one(tx)
        .await?
        .ok_or_else(|| Problem::internal("resolve queued report"))
}

async fn generate(ctx: &AppContext, row: &report::Model, deadline: Instant) -> Result<Outcome> {
    let tx = repository::snapshot(&ctx.db).await?;
    jobs::bound_transaction(&tx, deadline).await?;
    let access =
        directory::access_for_membership(&tx, row.organisation_id, row.requester_membership_id)
            .await?;
    let Some(access) = access.filter(|access| access.allows("see_reports")) else {
        tx.commit().await?;
        return Ok(Outcome::Ineligible);
    };
    let mut file = objects::spool().await?;
    csv::write(&tx, row, &access, &mut file).await?;
    tx.commit().await?;
    let key = objects::key("reports");
    objects::put(ctx, &key, MEDIA_TYPE, file).await?;
    Ok(Outcome::Ready(key))
}

async fn publish(tx: &DatabaseTransaction, row: report::Model, outcome: Outcome) -> Result<()> {
    let (state, key, failure) = match outcome {
        Outcome::Ready(key) => ("ready", Some(key), None),
        Outcome::Ineligible => ("failed", None, Some("requester_ineligible".into())),
        Outcome::Exhausted => ("failed", None, Some("generation_failed".into())),
    };
    let at = repository::command_time();
    let mut active: report::ActiveModel = row.into();
    active.state = Set(state.into());
    active.object_key = Set(key);
    active.failure_code = Set(failure);
    active.finished_at = Set(Some(at));
    active.updated_at = Set(at);
    let row = active.update(tx).await?;
    notifications::report_terminal(
        tx,
        row.organisation_id,
        row.id,
        row.requester_membership_id,
        at,
        state == "ready",
    )
    .await
}
