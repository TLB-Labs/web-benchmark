use std::{io::SeekFrom, path::Path};

use axum::{
    body::Body,
    http::{HeaderValue, header},
    response::{IntoResponse, Response},
};
use futures_util::{StreamExt, TryStreamExt, stream};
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

pub async fn put(ctx: &AppContext, key: &str, media: &str, mut file: File) -> Result<()> {
    file.seek(SeekFrom::Start(0))
        .await
        .map_err(|_| Problem::internal("rewind file spool"))?;
    let operator = ctx
        .shared_store
        .get::<Operator>()
        .ok_or_else(|| Problem::internal("resolve S3 operator"))?;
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
    let mut source = ctx
        .storage
        .download_stream(Path::new(key))
        .await
        .map_err(|_| Problem::internal("open stored file"))?;
    // Start the read before sending headers so a missing object is a contract problem.
    let first = source
        .next()
        .await
        .transpose()
        .map_err(|_| Problem::internal("read stored file"))?
        .ok_or_else(|| Problem::internal("read stored file"))?;
    let body = Body::from_stream(stream::once(async { Ok(first) }).chain(source));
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
    if let Some(size) = expected_length {
        response
            .headers_mut()
            .insert(header::CONTENT_LENGTH, HeaderValue::from(size));
    }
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
