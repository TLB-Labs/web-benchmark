use laravel::db::AnyTransaction;

pub async fn migrate(_: &mut AnyTransaction<'_>) -> laravel::Result<()> {
    // Canonical SQL was applied before this marker.
    Ok(())
}
