use std::{env, path::Path};

use laravel::Result;
use laravel::axum::body::Body;
use laravel::config::{
    Config, Env,
    filesystems::{S3Credentials, S3Disk},
};
use laravel::http::Response;
use laravel::storage::{self, Disk};
use tokio::fs::File;
use tokio_util::io::ReaderStream;
use uuid::Uuid;

use crate::problem::Problem;

const DISK: &str = "objects";

pub fn configure(config: &mut Config, _: &Env) {
    let Ok(endpoint) = env::var("WB_S3_ENDPOINT") else {
        return;
    };
    let mut disk = S3Disk::new(
        env::var("WB_S3_BUCKET").expect("object bucket must be configured"),
        env::var("WB_S3_REGION").expect("object region must be configured"),
    );
    disk.endpoint = Some(endpoint);
    disk.path_style = env::var("WB_S3_FORCE_PATH_STYLE").as_deref() == Ok("true");
    disk.credentials = Some(S3Credentials {
        access_key: env::var("WB_S3_ACCESS_KEY_ID").expect("object credentials must be configured"),
        secret_key: env::var("WB_S3_SECRET_ACCESS_KEY")
            .expect("object credentials must be configured"),
        session_token: None,
    });
    config.filesystems.add_disk(DISK, disk);
}

fn disk() -> Result<Disk> {
    storage::disk(DISK).map_err(|_| Problem::Unavailable.into())
}

pub async fn probe() -> Result<()> {
    disk()?
        .exists(".worker-readiness")
        .await
        .map_err(|_| Problem::Unavailable)?;
    Ok(())
}

pub fn new_key(collection: &str) -> String {
    format!("{collection}/{}", Uuid::new_v4())
}

pub async fn write(key: &str, path: &Path) -> Result<()> {
    let file = File::open(path).await.map_err(|_| Problem::Internal)?;
    disk()?
        .write_stream(key, ReaderStream::with_capacity(file, 128 * 1024))
        .await
        .map_err(|_| Problem::Unavailable.into())
}

pub async fn delete(key: &str) -> Result<()> {
    disk()?
        .delete(key)
        .await
        .map_err(|_| Problem::Unavailable.into())
}

pub async fn download(
    key: &str,
    media_type: &str,
    disposition: &str,
    expected_size: Option<u64>,
) -> Result<Response> {
    let read = disk()?
        .read_stream(key)
        .await
        .map_err(|_| Problem::Unavailable)?;
    Problem::Unavailable.require(expected_size.is_none_or(|size| size == read.metadata.size))?;
    Ok(Response::new(Body::from_stream(read.stream))
        .with_header("content-type", media_type)
        .with_header("content-disposition", disposition)
        .with_header("content-length", read.metadata.size.to_string()))
}
