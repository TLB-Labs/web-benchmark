use laravel::queue::{Attempt, Queueable, job};
use laravel::{Result, db};
use tokio::io::{AsyncWriteExt, BufWriter};
use tokio::time::Instant;

use crate::clock::command_time;
use crate::directory::{Member, read_snapshot, role_grants};
use crate::jobs;
use crate::models::{Membership, Organisation};
use crate::objects;
use crate::problem::Problem;

use super::{Report, csv};
use crate::work::{notifications::report_notification, required};

#[derive(Queueable)]
pub struct GenerateReport {
    pub organisation: i64,
    pub id: i64,
}

#[job(queue = "reports", tries = 3, backoff = 2.seconds(), timeout = 125.seconds())]
impl GenerateReport {
    async fn handle(self, attempt: &Attempt) -> Result<()> {
        let deadline = jobs::deadline();
        jobs::until(deadline, self.generate(attempt, deadline))
            .await
            .map_err(jobs::redact)
    }
}

impl GenerateReport {
    async fn generate(self, attempt: &Attempt, deadline: Instant) -> Result<()> {
        let attempt_number = attempt.number() as i32;
        let report = db::transaction(async |_| {
            jobs::bound_transaction(deadline).await?;
            let query = Report::in_organisation(self.organisation).filter(Report::id.eq(self.id));
            let report = required(query.clone().lock_for_update(), self.id).await?;
            if report.finished_at.is_some() {
                jobs::effect_committed(attempt).await?;
                return Ok(None);
            }
            Problem::Unavailable.require(report.attempt_number < attempt_number)?;
            query
                .update()
                .state("running".to_owned())
                .attempt_number(attempt_number)
                .updated_at(command_time())
                .await?;
            Ok(Some(report))
        })
        .await?;
        let Some(report) = report else { return Ok(()) };

        let (file, path) = tempfile::NamedTempFile::new()?.into_parts();
        let mut output = BufWriter::with_capacity(128 * 1024, tokio::fs::File::from_std(file));
        let eligible = db::transaction(async |_| {
            read_snapshot().await?;
            jobs::bound_transaction(deadline).await?;
            let membership = required(
                Membership::in_organisation(self.organisation),
                report.requester_membership_id,
            )
            .await?;
            let permissions = role_grants(self.organisation, membership.role_id).await?;
            let actor = Member {
                membership,
                permissions,
            };
            if actor.membership.state != "active" || !actor.allows("see_reports") {
                return Ok(false);
            }
            let organisation = required(Organisation::query(), self.organisation).await?;
            csv::write(&report, &actor, &organisation.currency, &mut output).await?;
            output.flush().await?;
            Ok(true)
        })
        .await?;
        drop(output);

        let outcome = if eligible {
            let key = format!("{}.csv", objects::new_key("reports"));
            objects::write(&key, &path).await?;
            Outcome::Ready(key)
        } else {
            Outcome::Failed("requester_ineligible")
        };

        db::transaction(async |_| {
            jobs::bound_transaction(deadline).await?;
            let report = required(
                Report::in_organisation(self.organisation).lock_for_update(),
                self.id,
            )
            .await?;
            Problem::Unavailable
                .require(report.finished_at.is_none() && report.attempt_number == attempt_number)?;
            finish(&report, outcome).await?;
            jobs::effect_committed(attempt).await
        })
        .await
    }
}

enum Outcome {
    Ready(String),
    Failed(&'static str),
}

async fn finish(report: &Report, outcome: Outcome) -> Result<()> {
    let now = command_time();
    let (state, key, failure) = match outcome {
        Outcome::Ready(key) => ("ready", Some(key), None),
        Outcome::Failed(code) => ("failed", None, Some(code.to_owned())),
    };
    let organisation = report.organisation_id;
    let requester = report.requester_membership_id;
    Report::in_organisation(organisation)
        .filter(Report::id.eq(report.id))
        .update()
        .state(state.to_owned())
        .object_key(key)
        .failure_code(failure)
        .finished_at(Some(now))
        .updated_at(now)
        .await?;
    // Take the notification's organisation foreign-key lock before the membership
    // lock, in the same order as directory commands.
    db::query!("SELECT id FROM organisations WHERE id = {organisation} FOR KEY SHARE")
        .select()
        .await?;
    let active = Membership::in_organisation(organisation)
        .filter(Membership::id.eq(requester) & Membership::state.eq("active"))
        .shared_lock()
        .first()
        .await?;
    if active.is_some() {
        report_notification(organisation, requester, report.id, state == "ready", now).await?;
    }
    Ok(())
}

/// The queue records terminal failures while deleting the exhausted reservation. Recover
/// report publication from that durable record even if the worker dies during settlement.
pub async fn settle_failures() -> Result<()> {
    let pending: Vec<(i64, i64, i64)> = db::query!(
        "SELECT f.id, r.organisation_id, r.id
         FROM failed_jobs f
         JOIN reports r ON r.organisation_id = (f.payload::jsonb -> 'data' ->> 'organisation')::bigint
                       AND r.id = (f.payload::jsonb -> 'data' ->> 'id')::bigint
         WHERE f.queue = 'reports' AND NOT f.report_settled
         ORDER BY f.id LIMIT 25"
    ).select_as().await.map_err(jobs::redact)?;
    for (failure, organisation, id) in pending {
        db::transaction(async |_| {
            jobs::bound_transaction(jobs::deadline()).await?;
            let report =
                required(Report::in_organisation(organisation).lock_for_update(), id).await?;
            if report.finished_at.is_none() {
                finish(&report, Outcome::Failed("generation_failed")).await?;
            }
            db::query!("UPDATE failed_jobs SET report_settled = true WHERE id = {failure}")
                .update()
                .await?;
            Ok(())
        })
        .await
        .map_err(jobs::redact)?;
    }
    Ok(())
}
