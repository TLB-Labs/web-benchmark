use sea_orm_migration::{MigrationTrait, MigratorTrait};

pub struct Migrator;

#[async_trait::async_trait]
impl MigratorTrait for Migrator {
    fn migrations() -> Vec<Box<dyn MigrationTrait>> {
        // Only the framework migration ledger is created during preparation.
        // The platform applies and verifies the canonical schema.
        Vec::new()
    }
}
