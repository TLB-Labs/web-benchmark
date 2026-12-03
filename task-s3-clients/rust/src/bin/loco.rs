use anyhow::{Result, ensure};
use loco_rs::storage::{Storage, drivers::aws, stream::BytesStream};
use s3_clients::{env, key, source, verify};
use std::path::Path;

#[tokio::main]
async fn main() -> Result<()> {
    let driver = aws::with_credentials_and_endpoint(
        &env("S3_BUCKET"),
        &env("AWS_REGION"),
        &env("S3_ENDPOINT"),
        aws::Credential {
            key_id: env("AWS_ACCESS_KEY_ID"),
            secret_key: env("AWS_SECRET_ACCESS_KEY"),
            token: None,
        },
    )?;
    let storage = Storage::single(driver);
    let key = key("loco", "default");
    let path = Path::new(&key);
    println!("loco-rs 1.4.0 / OpenDAL 0.58.2 mode=default key={key}");
    storage.upload_stream(path, BytesStream::from_body_stream(source().await?)).await?;
    println!("PASS upload using Loco upload_stream");
    verify(storage.download_stream(path).await?).await?;
    storage.delete(path).await?;
    ensure!(!storage.exists(path).await?);
    println!("PASS delete and HEAD 404");
    storage.delete(Path::new(&format!("{key}-never-created"))).await?;
    println!("PASS delete missing key");
    Ok(())
}
