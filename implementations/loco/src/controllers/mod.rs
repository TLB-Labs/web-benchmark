pub mod activity_log;
pub mod contributions;
pub mod customers;
pub mod dashboard;
pub mod identity;
pub mod memberships;
pub mod notifications;
pub mod organisations;
pub mod projects;
pub mod reports;
pub mod roles;
pub mod tasks;
pub mod work_orders;

use axum::http::Uri;
use sea_orm::{DatabaseConnection, DatabaseTransaction, TransactionTrait};

use crate::{
    auth::SignedIn,
    directory,
    models::organisation,
    problem::{Kind, Result},
    repository, wire,
};

pub fn organisation_id(uri: &Uri) -> Result<i64> {
    wire::path_id(uri, 2, "organisationId")
}

pub async fn begin_write(
    db: &DatabaseConnection,
    id: i64,
    actor: &SignedIn,
) -> Result<(
    DatabaseTransaction,
    organisation::Model,
    directory::MembershipAccess,
)> {
    let tx = db.begin().await?;
    directory::active(&tx, id, actor.user_id)
        .await?
        .ok_or(Kind::NotFound)?;
    let organisation = repository::lock_organisation(&tx, id).await?;
    let access = directory::access(&tx, id, actor.user_id).await?;
    Ok((tx, organisation, access))
}
