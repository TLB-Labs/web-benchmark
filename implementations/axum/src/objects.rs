use std::{env, time::Duration};

use axum::{
    body::Body,
    http::header,
    response::{IntoResponse, Response},
};
use object_store::{
    Attribute, ClientOptions, ObjectStore, ObjectStoreExt, WriteMultipart,
    aws::{AmazonS3, AmazonS3Builder},
    path::Path,
};
use tokio::{
    fs::File,
    io::{AsyncReadExt, AsyncSeekExt},
};

use crate::problem::{Problem, Result};

const PART_SIZE: usize = 5 * 1024 * 1024;
const READ_SIZE: usize = 64 * 1024;

pub fn connect() -> std::result::Result<AmazonS3, &'static str> {
    let value = |name| env::var(name).map_err(|_| "S3 configuration is incomplete");
    if value("WB_S3_FORCE_PATH_STYLE")? != "true" {
        return Err("S3 path-style addressing is required");
    }
    AmazonS3Builder::new()
        .with_endpoint(value("WB_S3_ENDPOINT")?)
        .with_region(value("WB_S3_REGION")?)
        .with_bucket_name(value("WB_S3_BUCKET")?)
        .with_access_key_id(value("WB_S3_ACCESS_KEY_ID")?)
        .with_secret_access_key(value("WB_S3_SECRET_ACCESS_KEY")?)
        .with_virtual_hosted_style_request(false)
        .with_disable_bulk_delete(true)
        .with_client_options(
            ClientOptions::new()
                .with_allow_http(true)
                .with_connect_timeout(Duration::from_secs(5))
                .with_timeout(Duration::from_secs(125)),
        )
        .build()
        .map_err(|_| "S3 client setup failed")
}

pub async fn ready(store: &AmazonS3) -> bool {
    store
        .list_with_delimiter(Some(&Path::from("_health")))
        .await
        .is_ok()
}

pub fn key(collection: &str) -> Result<String> {
    let mut bytes = [0; 16];
    getrandom::fill(&mut bytes).map_err(|_| Problem::internal("allocate object key"))?;
    Ok(format!("{collection}/{}", hex::encode(bytes)))
}

pub async fn spool() -> Result<File> {
    let file = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| Problem::internal("start file spool"))?
        .map_err(|_| Problem::internal("open file spool"))?;
    Ok(File::from_std(file))
}

pub async fn put(
    store: &AmazonS3,
    key: &str,
    file: &mut File,
    size: u64,
    media_type: &str,
) -> Result<()> {
    file.rewind()
        .await
        .map_err(|_| Problem::internal("rewind file spool"))?;
    let attributes = [(
        Attribute::ContentType,
        object_store::AttributeValue::from(media_type.to_owned()),
    )]
    .into_iter()
    .collect::<object_store::Attributes>();
    let path = Path::from(key);
    if size <= PART_SIZE as u64 {
        let mut bytes = vec![0; size as usize];
        file.read_exact(&mut bytes)
            .await
            .map_err(|_| Problem::internal("read file spool"))?;
        store
            .put_opts(&path, bytes.into(), attributes.into())
            .await
            .map_err(|_| Problem::internal("write stored object"))?;
        return Ok(());
    }
    let upload = store
        .put_multipart_opts(&path, attributes.into())
        .await
        .map_err(|_| Problem::internal("start object upload"))?;
    let mut writer = WriteMultipart::new_with_chunk_size(upload, PART_SIZE);
    let mut remaining = size;
    let mut buffer = vec![0; READ_SIZE];
    while remaining > 0 {
        let len = remaining.min(READ_SIZE as u64) as usize;
        if file.read_exact(&mut buffer[..len]).await.is_err() {
            let _ = writer.abort().await;
            return Err(Problem::internal("read file spool"));
        }
        if writer.wait_for_capacity(1).await.is_err() {
            let _ = writer.abort().await;
            return Err(Problem::internal("write object part"));
        }
        writer.write(&buffer[..len]);
        remaining -= len as u64;
    }
    writer
        .finish()
        .await
        .map_err(|_| Problem::internal("finish object upload"))?;
    Ok(())
}

pub async fn download(
    store: &AmazonS3,
    key: &str,
    media_type: &str,
    disposition: &str,
) -> Result<Response> {
    let object = store
        .get(&Path::from(key))
        .await
        .map_err(|_| Problem::internal("read stored object"))?;
    let length = object.meta.size.to_string();
    Ok((
        [
            (header::CONTENT_TYPE, media_type),
            (header::CONTENT_DISPOSITION, disposition),
            (header::CONTENT_LENGTH, &length),
        ],
        Body::from_stream(object.into_stream()),
    )
        .into_response())
}

pub async fn delete(store: &AmazonS3, key: &str) -> Result<()> {
    match store.delete(&Path::from(key)).await {
        Ok(()) | Err(object_store::Error::NotFound { .. }) => Ok(()),
        Err(_) => Err(Problem::internal("delete stored object")),
    }
}
