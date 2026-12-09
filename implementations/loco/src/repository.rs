use crate::{
    models::{membership, organisation, user},
    problem::{Kind, Result},
};
use chrono::FixedOffset;
use sea_orm::{
    AccessMode, ColumnTrait, ConnectionTrait, DatabaseConnection, DatabaseTransaction, EntityTrait,
    IsolationLevel, QueryFilter, QuerySelect, Statement, TransactionTrait, sea_query::Expr,
};

pub type Instant = chrono::DateTime<FixedOffset>;

pub fn command_time() -> Instant {
    chrono::Utc::now().fixed_offset()
}

pub async fn snapshot(db: &DatabaseConnection) -> Result<DatabaseTransaction> {
    Ok(db
        .begin_with_config(
            Some(IsolationLevel::RepeatableRead),
            Some(AccessMode::ReadOnly),
        )
        .await?)
}

pub async fn lock_email(db: &DatabaseTransaction, email: &str) -> Result<()> {
    db.query_one_raw(Statement::from_sql_and_values(
        db.get_database_backend(),
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        [email.into()],
    ))
    .await?;
    Ok(())
}

pub async fn lock_organisation(db: &DatabaseTransaction, id: i64) -> Result<organisation::Model> {
    organisation_for_write(db, id, sea_orm::sea_query::LockType::Update).await
}

pub async fn organisation_for_write(
    db: &DatabaseTransaction,
    id: i64,
    lock: sea_orm::sea_query::LockType,
) -> Result<organisation::Model> {
    organisation::Entity::find_by_id(id)
        .lock(lock)
        .one(db)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

fn normalized_email(column: impl ColumnTrait) -> sea_orm::sea_query::Expr {
    Expr::cust_with_expr(r#"lower(btrim($1) COLLATE "C")"#, column.into_expr())
}

pub async fn user_by_email(db: &impl ConnectionTrait, email: &str) -> Result<Option<user::Model>> {
    use sea_orm::sea_query::ExprTrait;
    Ok(user::Entity::find()
        .filter(normalized_email(user::Column::Email).eq(email))
        .one(db)
        .await?)
}

pub fn invitations(email: &str) -> sea_orm::Select<membership::Entity> {
    use sea_orm::sea_query::ExprTrait;
    membership::Entity::find()
        .filter(membership::Column::State.eq("invited"))
        .filter(normalized_email(membership::Column::InvitedEmail).eq(email))
}

pub fn check_version(current: i32, supplied: i32) -> Result<()> {
    if current == supplied {
        Ok(())
    } else {
        Err(Kind::StaleVersion.into())
    }
}
