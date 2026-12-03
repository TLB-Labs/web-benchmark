mod entities;

use entities::*;
use sea_orm::{Database, DbBackend, EntityTrait, QueryFilter, Schema, Set};
use sea_orm::entity::prelude::*;
use sea_orm_migration::prelude::*;

struct Migrator;

#[async_trait::async_trait]
impl MigratorTrait for Migrator {
    fn migrations() -> Vec<Box<dyn MigrationTrait>> {
        vec![Box::new(Canonical)]
    }
}

#[derive(Debug)]
struct Canonical;
impl MigrationName for Canonical {
    fn name(&self) -> &str { "m20261203_000000_canonical" }
}

#[async_trait::async_trait]
impl MigrationTrait for Canonical {
    async fn up(&self, _: &SchemaManager) -> Result<(), DbErr> {
        // Canonical SQL was applied before this marker.
        Ok(())
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt().with_ansi(false).with_target(false).with_max_level(tracing_subscriber::filter::LevelFilter::WARN).init();
    println!("Loco 1.4.0, SeaORM 2.0.4");
    let db = Database::connect(std::env::var("DATABASE_URL")?).await?;
    loco_rs::db::migrate::<Migrator>(&db).await?;
    assert_eq!(Migrator::get_applied_migrations(&db).await?.len(), 1);
    println!("PASS Loco migration marker recorded");

    let organisation = 5000000001;
    let member = 5100000001;
    let order = work_order::Entity::find_by_id(5300000001_i64)
        .filter(work_order::Column::OrganisationId.eq(organisation))
        .one(&db)
        .await?
        .expect("work order");
    let task = task::ActiveModel {
        organisation_id: Set(order.organisation_id),
        work_order_id: Set(order.id),
        title: Set("Inspect".into()),
        created_at: Set("2026-12-03T12:34:56.123456+00:00".parse()?),
        ..Default::default()
    }.insert(&db).await?;
    let comment = comment::ActiveModel {
        organisation_id: Set(organisation),
        author_membership_id: Set(member),
        task_id: Set(Some(task.id)),
        body: Set("Task note".into()),
        ..Default::default()
    }.insert(&db).await?;
    comment::ActiveModel {
        organisation_id: Set(organisation),
        author_membership_id: Set(member),
        work_order_id: Set(Some(order.id)),
        body: Set("Work order note".into()),
        ..Default::default()
    }.insert(&db).await?;
    let attachment = attachment::ActiveModel {
        organisation_id: Set(organisation),
        uploader_membership_id: Set(member),
        task_id: Set(Some(task.id)),
        object_key: Set("task-file".into()),
        ..Default::default()
    }.insert(&db).await?;

    assert_eq!(task.find_related(work_order::Entity).one(&db).await?.unwrap().id, order.id);
    assert_eq!(comment.find_related(task::Entity).one(&db).await?.unwrap().id, task.id);
    assert_eq!(attachment.find_related(task::Entity).one(&db).await?.unwrap().id, task.id);
    let loaded = work_order::Entity::load()
        .filter(work_order::Column::OrganisationId.eq(organisation))
        .filter(work_order::Column::Id.eq(order.id))
        .with((task::Entity, comment::Entity))
        .with(comment::Entity)
        .one(&db)
        .await?
        .expect("eager loaded work order");
    assert_eq!(loaded.tasks.len(), 1);
    assert_eq!(loaded.tasks[0].id, task.id);
    assert_eq!(loaded.tasks[0].comments.len(), 1);
    assert_eq!(loaded.tasks[0].comments[0].body, "Task note");
    assert_eq!(loaded.comments.len(), 1);
    assert_eq!(loaded.comments[0].body, "Work order note");
    println!("PASS association writes and reads, composite entity loader, task ID {}", task.id);

    let probe = Database::connect(std::env::var("DRIFT_DATABASE_URL")?).await?;
    println!("Experimental additive SeaORM schema sync on a separate disposable schema clone");
    let sync = Schema::new(DbBackend::Postgres).builder()
        .register(organisation::Entity)
        .register(membership::Entity)
        .register(project::Entity)
        .register(work_order_counter::Entity)
        .register(work_order::Entity)
        .register(task::Entity)
        .register(comment::Entity)
        .register(attachment::Entity);
    if let Err(error) = sync.sync(&probe).await {
        println!("FAIL SeaORM schema sync: {error}");
    }
    Ok(())
}
