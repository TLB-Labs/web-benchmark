use chrono::{DateTime, NaiveDate, Utc};
use loco_rs::{Error, app::AppContext};
use sea_orm::{ConnectionTrait, DatabaseTransaction, EntityTrait, QuerySelect, Statement};

use crate::{
    models::organisation,
    problem::{Kind, Problem, Result},
};

/// Observation time for business-local queries. Sessions and command timestamps use wall time.
pub fn business_now() -> loco_rs::Result<Option<DateTime<Utc>>> {
    match std::env::var("WB_BUSINESS_NOW") {
        Ok(instant) => instant
            .parse()
            .map(Some)
            .map_err(|_| Error::Message("WB_BUSINESS_NOW must be an RFC 3339 instant".into())),
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(_) => Err(Error::Message(
            "WB_BUSINESS_NOW must be an RFC 3339 instant".into(),
        )),
    }
}

pub async fn local_date(
    ctx: &AppContext,
    db: &DatabaseTransaction,
    organisation: i64,
) -> Result<NaiveDate> {
    Ok(observation(ctx, db, organisation).await?.1)
}

pub async fn observation(
    ctx: &AppContext,
    db: &DatabaseTransaction,
    organisation: i64,
) -> Result<(DateTime<Utc>, NaiveDate)> {
    let zone = organisation::Entity::find_by_id(organisation)
        .select_only()
        .column(organisation::Column::TimeZone)
        .into_tuple::<String>()
        .one(db)
        .await?
        .ok_or(Kind::NotFound)?;
    // The shared store holds the optional platform observation instant.
    let at = ctx
        .shared_store
        .get_ref::<Option<DateTime<Utc>>>()
        .ok_or_else(|| Problem::internal("resolve business clock"))?
        .unwrap_or_else(Utc::now);
    let row = db
        .query_one_raw(Statement::from_sql_and_values(
            db.get_database_backend(),
            "SELECT ($1::timestamptz AT TIME ZONE $2)::date AS today",
            [at.fixed_offset().into(), zone.into()],
        ))
        .await?
        .ok_or_else(|| Problem::internal("resolve organisation date"))?;
    Ok((at, row.try_get("", "today")?))
}
