use anyhow::{Result, ensure};
use bytes::Bytes;
use futures_util::{Stream, TryStreamExt};
use sha2::{Digest, Sha256};
use std::io;
use tokio_util::io::ReaderStream;

pub fn env(name: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| panic!("missing {name}"))
}

pub fn key(client: &str, mode: &str) -> String {
    format!("{}/{client}/{mode}/attachment.bin", env("S3_RUN"))
}

pub async fn source() -> Result<ReaderStream<tokio::fs::File>> {
    Ok(ReaderStream::with_capacity(
        tokio::fs::File::open(env("S3_FILE")).await?,
        128 * 1024,
    ))
}

pub async fn verify<E>(stream: impl Stream<Item = Result<Bytes, E>>) -> Result<()>
where
    E: Into<anyhow::Error>,
{
    let mut stream = std::pin::pin!(stream);
    let (mut hash, mut count, mut largest) = (Sha256::new(), 0, 0);
    while let Some(chunk) = stream.try_next().await.map_err(Into::into)? {
        hash.update(&chunk);
        count += chunk.len();
        largest = largest.max(chunk.len());
    }
    let actual = format!("{:x}", hash.finalize());
    let expected = tokio::fs::read_to_string("/fixture/sha256").await?;
    ensure!(count == 10_000_000 && actual == expected.trim(), "download mismatch: {count} {actual}");
    ensure!(largest < count, "download delivered one whole object");
    println!("PASS download bytes={count} sha256={actual} largest chunk={largest}");
    Ok(())
}

pub fn io_error(error: impl std::error::Error + Send + Sync + 'static) -> io::Error {
    io::Error::other(error)
}
