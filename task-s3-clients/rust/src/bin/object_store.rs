use anyhow::{Result, ensure};
use futures_util::TryStreamExt;
use object_store::{
    ObjectStoreExt, WriteMultipart,
    aws::{AmazonS3Builder, Checksum},
    path::Path,
};
use s3_clients::{env, key, source, verify};

#[tokio::main]
async fn main() -> Result<()> {
    let mode = std::env::args().nth(1).expect("checksum mode");
    let mut builder = AmazonS3Builder::new()
        .with_bucket_name(env("S3_BUCKET"))
        .with_region(env("AWS_REGION"))
        .with_endpoint(env("S3_ENDPOINT"))
        .with_access_key_id(env("AWS_ACCESS_KEY_ID"))
        .with_secret_access_key(env("AWS_SECRET_ACCESS_KEY"))
        .with_allow_http(true);
    if mode == "crc64" {
        builder = builder.with_checksum_algorithm(Checksum::CRC64NVME);
    }
    let store = builder.build()?;
    let key = key("object-store", &mode);
    let path = Path::from(key.as_str());
    println!("object_store 0.14.2 mode={mode} key={key}");
    let upload = store.put_multipart(&path).await?;
    let mut writer = WriteMultipart::new_with_chunk_size(upload, 5 * 1024 * 1024);
    let mut input = source().await?;
    while let Some(chunk) = input.try_next().await? {
        writer.wait_for_capacity(1).await?;
        writer.put(chunk);
    }
    writer.finish().await?;
    println!("PASS upload file stream with 5 MiB parts");
    verify(store.get(&path).await?.into_stream()).await?;
    store.delete(&path).await?;
    ensure!(matches!(store.head(&path).await, Err(object_store::Error::NotFound { .. })));
    println!("PASS delete and HEAD 404");
    store.delete(&Path::from(format!("{key}-never-created"))).await?;
    println!("PASS delete missing key");
    Ok(())
}
