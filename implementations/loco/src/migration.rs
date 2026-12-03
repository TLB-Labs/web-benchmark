use sea_orm_migration::{MigrationTrait, MigratorTrait, prelude::*};

pub struct Migrator;

#[async_trait::async_trait]
impl MigratorTrait for Migrator {
    fn migrations() -> Vec<Box<dyn MigrationTrait>> {
        // The platform owns all business tables. Only entry bookkeeping lives here.
        vec![Box::new(JobAttempts)]
    }
}

struct JobAttempts;

impl MigrationName for JobAttempts {
    fn name(&self) -> &str {
        "m0001_job_attempts"
    }
}

#[async_trait::async_trait]
impl MigrationTrait for JobAttempts {
    async fn up(&self, manager: &SchemaManager) -> Result<(), DbErr> {
        manager
            .get_connection()
            .execute_unprepared(include_str!("../migrations/0001_job_attempts.sql"))
            .await?;
        Ok(())
    }

    async fn down(&self, manager: &SchemaManager) -> Result<(), DbErr> {
        manager
            .drop_table(
                Table::drop()
                    .table(Alias::new("loco_job_attempts"))
                    .to_owned(),
            )
            .await
    }
}
