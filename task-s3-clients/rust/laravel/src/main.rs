use anyhow::{Result, anyhow, ensure};
use futures_util::TryStreamExt;
use laravel::{
    config::filesystems::{Filesystems, S3Credentials, S3Disk},
    storage::StorageManager,
};
use sha2::{Digest, Sha256};
use std::{env::var, path::Path};
use tokio_util::io::ReaderStream;

fn framework_error(error: laravel::Error) -> anyhow::Error {
    anyhow!("{error:#}")
}

#[tokio::main]
async fn main() -> Result<()> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let mode = var("S3_MODE")?;
    let mut config = Filesystems::default();
    let mut disk = S3Disk::new(var("S3_BUCKET")?, var("AWS_REGION")?);
    disk.endpoint = Some(var("S3_ENDPOINT")?);
    disk.path_style = true;
    disk.credentials = Some(S3Credentials {
        access_key: var("AWS_ACCESS_KEY_ID")?,
        secret_key: var("AWS_SECRET_ACCESS_KEY")?,
        session_token: None,
    });
    config.add_disk("s3", disk);
    let storage = StorageManager::new(&config, Path::new("/tmp"));
    let disk = storage.disk("s3").map_err(framework_error)?;
    let key = format!("{}/laravel-rust/{mode}/attachment.bin", var("S3_RUN")?);
    println!("laravel-rust 0.1.4 / aws-sdk-s3 1.154.0 mode={mode} key={key}");
    let input = ReaderStream::with_capacity(tokio::fs::File::open(var("S3_FILE")?).await?, 128 * 1024);
    let upload = disk.write_stream(&key, input).await;
    if upload.is_ok() {
        println!("PASS upload using Laravel write_stream");
        let mut stream = disk.read_stream(&key).await.map_err(framework_error)?.stream;
        let (mut hash, mut count, mut largest) = (Sha256::new(), 0, 0);
        while let Some(chunk) = stream.try_next().await.map_err(framework_error)? {
            hash.update(&chunk);
            count += chunk.len();
            largest = largest.max(chunk.len());
        }
        let actual = format!("{:x}", hash.finalize());
        let expected = tokio::fs::read_to_string("/fixture/sha256").await?;
        ensure!(count == 10_000_000 && actual == expected.trim(), "download mismatch: {count} {actual}");
        ensure!(largest < count, "download delivered one whole object");
        println!("PASS download bytes={count} sha256={actual} largest chunk={largest}");
    } else {
        println!("SKIP download after upload failure");
    }
    disk.delete(&key).await.map_err(framework_error)?;
    ensure!(!disk.exists(&key).await.map_err(framework_error)?);
    println!("PASS delete and HEAD 404 (absent after delete)");
    disk.delete(&format!("{key}-never-created")).await.map_err(framework_error)?;
    println!("PASS delete missing key");
    upload.map_err(framework_error)?;
    Ok(())
}
