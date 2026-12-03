use std::{
    io::{self, SeekFrom},
    path::Path,
};

use axum::{
    body::Body,
    http::{HeaderValue, header},
    response::{IntoResponse, Response},
};
use futures_util::TryStreamExt;
use loco_rs::app::AppContext;
use opendal::Operator;
use tokio::{fs::File, io::AsyncSeekExt};
use tokio_util::io::ReaderStream;
use uuid::Uuid;

use crate::problem::{Problem, Result};

pub async fn spool() -> Result<File> {
    let file = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| Problem::internal("open file spool"))?
        .map_err(|_| Problem::internal("open file spool"))?;
    Ok(File::from_std(file))
}

pub fn key(prefix: &str) -> String {
    format!("{prefix}/{}", Uuid::new_v4())
}

fn operator(ctx: &AppContext) -> Result<Operator> {
    ctx.shared_store
        .get::<Operator>()
        .ok_or_else(|| Problem::internal("resolve S3 operator"))
}

pub async fn put(ctx: &AppContext, key: &str, media: &str, mut file: File) -> Result<()> {
    file.seek(SeekFrom::Start(0))
        .await
        .map_err(|_| Problem::internal("rewind file spool"))?;
    let operator = operator(ctx)?;
    // Loco's storage stream does not take write options. Use the same
    // OpenDAL writer with the canonical media type on the stored object.
    let mut writer = operator
        .writer_with(key)
        .content_type(media)
        .await
        .map_err(|_| Problem::internal("open S3 writer"))?;
    let mut source = ReaderStream::with_capacity(file, 64 * 1024);
    while let Some(chunk) = source
        .try_next()
        .await
        .map_err(|_| Problem::internal("read file spool"))?
    {
        writer
            .write(chunk)
            .await
            .map_err(|_| Problem::internal("write stored file"))?;
    }
    writer
        .close()
        .await
        .map_err(|_| Problem::internal("finish stored file"))?;
    Ok(())
}

pub async fn delete(ctx: &AppContext, key: &str) -> Result<()> {
    ctx.storage
        .delete(Path::new(key))
        .await
        .map_err(|_| Problem::internal("delete stored file"))
}

pub async fn download(
    ctx: &AppContext,
    key: &str,
    media: &str,
    disposition: String,
    expected_length: Option<i32>,
) -> Result<Response> {
    let reader = operator(ctx)?
        .reader(key)
        .await
        .map_err(|_| Problem::internal("open stored file reader"))?;
    let mut source = reader
        .into_bytes_stream(..)
        .await
        .map_err(|_| Problem::internal("open stored file stream"))?;
    // Read the metadata from the same GET that supplies the response body.
    let size = source
        .metadata()
        .await
        .map_err(|_| Problem::internal("read stored file metadata"))?
        .content_length();
    if expected_length.is_some_and(|expected| size != expected as u64) {
        return Err(Problem::internal(
            "stored file length differs from attachment metadata",
        ));
    }
    let body = Body::from_stream(source.map_err(|_| io::Error::other("stored file read failed")));
    let mut response = (
        [
            (
                header::CONTENT_TYPE,
                HeaderValue::from_str(media).expect("canonical file media type"),
            ),
            (
                header::CONTENT_DISPOSITION,
                HeaderValue::from_str(&disposition).expect("encoded file name"),
            ),
        ],
        body,
    )
        .into_response();
    response
        .headers_mut()
        .insert(header::CONTENT_LENGTH, HeaderValue::from(size));
    Ok(response)
}

pub fn attachment_disposition(name: &str) -> String {
    let fallback: String = name
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, ' ' | '.' | '-' | '_') {
                c
            } else {
                '_'
            }
        })
        .collect();
    let fallback = match fallback.trim_matches(' ') {
        "" | "." | ".." => "attachment",
        _ => &fallback,
    };
    let mut encoded = String::with_capacity(name.len());
    use std::fmt::Write;
    for byte in name.bytes() {
        if byte.is_ascii_alphanumeric() || b"!#$&+-.^_`|~".contains(&byte) {
            encoded.push(char::from(byte));
        } else {
            write!(encoded, "%{byte:02X}").expect("writing to a String");
        }
    }
    format!("attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}")
}
