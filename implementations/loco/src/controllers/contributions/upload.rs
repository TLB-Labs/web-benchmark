use axum::{
    extract::{FromRequest, Multipart, Request, multipart::MultipartError},
    http::{StatusCode, header},
};
use serde_json::json;
use tokio::{fs::File, io::AsyncWriteExt};

use super::Parent;
use crate::{
    objects,
    problem::{FieldError, Kind, Problem, Result},
    wire,
};

const MAX_FILE: usize = 10_000_000;
const MAX_PARENT_FIELD: usize = 64;

fn multipart_error(error: MultipartError) -> Kind {
    if error.status() == StatusCode::PAYLOAD_TOO_LARGE {
        Kind::AttachmentTooLarge
    } else {
        Kind::MalformedRequest
    }
}
pub(super) struct Upload {
    pub file: File,
    pub name: String,
    pub media_type: &'static str,
    pub size: usize,
}

fn field(pointer: &str, code: &'static str) -> Problem {
    Problem::fields(
        Kind::ValidationFailed,
        vec![FieldError::new("multipart", pointer, code)],
    )
}

fn media_type(declared: Option<&str>, prefix: &[u8]) -> Result<&'static str> {
    let declared: mime::Mime = declared
        .and_then(|value| value.parse().ok())
        .ok_or(Kind::UnsupportedMediaType)?;
    let canonical = match declared.essence_str().to_ascii_lowercase().as_str() {
        "text/plain" => "text/plain",
        "text/csv" => "text/csv",
        "application/pdf" => "application/pdf",
        "image/jpeg" => "image/jpeg",
        "image/png" => "image/png",
        _ => return Err(Kind::UnsupportedMediaType.into()),
    };
    let mut parameters = declared.params();
    if let Some((name, value)) = parameters.next() {
        if !canonical.starts_with("text/")
            || name != mime::CHARSET
            || !value.as_str().eq_ignore_ascii_case("utf-8")
            || parameters.next().is_some()
        {
            return Err(Kind::UnsupportedMediaType.into());
        }
    }
    let detected = if prefix.starts_with(b"%PDF-") {
        Some("application/pdf")
    } else if prefix.starts_with(b"\xff\xd8\xff") {
        Some("image/jpeg")
    } else if prefix.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some("image/png")
    } else {
        None
    };
    if detected.map_or(!canonical.starts_with("text/"), |binary| {
        binary != canonical
    }) {
        return Err(Kind::UnsupportedMediaType.into());
    }
    Ok(canonical)
}

pub(super) async fn parse(request: Request) -> Result<(Parent, Upload)> {
    let media = request
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok());
    if !media.is_some_and(|value| {
        value
            .split(';')
            .next()
            .is_some_and(|kind| kind.trim().eq_ignore_ascii_case("multipart/form-data"))
    }) {
        return Err(Kind::UnsupportedMediaType.into());
    }
    let mut multipart = Multipart::from_request(request, &())
        .await
        .map_err(|_| Kind::MalformedRequest)?;
    let mut parent_type = None;
    let mut parent_id = None;
    // Hold semantic errors until Axum has validated the multipart framing.
    let mut file = None;
    let mut errors = Vec::new();
    while let Some(mut part) = multipart.next_field().await.map_err(multipart_error)? {
        let name = part.name().unwrap_or("").to_owned();
        match name.as_str() {
            "parentType" | "parentId" => {
                let target = if name == "parentType" {
                    &mut parent_type
                } else {
                    &mut parent_id
                };
                let mut bytes = Vec::new();
                let mut oversized = false;
                while let Some(chunk) = part.chunk().await.map_err(multipart_error)? {
                    if bytes.len() + chunk.len() <= MAX_PARENT_FIELD && !oversized {
                        bytes.extend_from_slice(&chunk);
                    } else {
                        oversized = true;
                    }
                }
                if oversized {
                    errors.push(FieldError::new(
                        "multipart",
                        &name,
                        if name == "parentType" {
                            "invalid_value"
                        } else {
                            "invalid_format"
                        },
                    ));
                }
                let text = String::from_utf8(bytes).map_err(|_| Kind::MalformedRequest)?;
                if target.replace(text).is_some() {
                    errors.push(FieldError::new("multipart", &name, "duplicate"));
                }
            }
            "file" if file.is_none() => {
                let name = part.file_name().map(str::to_owned);
                let declared = part.content_type().map(str::to_owned);
                let mut spool = objects::spool().await?;
                let mut size = 0;
                let mut prefix = Vec::with_capacity(8);
                while let Some(chunk) = part.chunk().await.map_err(multipart_error)? {
                    size += chunk.len();
                    if size > MAX_FILE {
                        return Err(Kind::AttachmentTooLarge.into());
                    }
                    prefix.extend_from_slice(&chunk[..chunk.len().min(8 - prefix.len())]);
                    spool
                        .write_all(&chunk)
                        .await
                        .map_err(|_| Problem::internal("write attachment spool"))?;
                }
                spool
                    .flush()
                    .await
                    .map_err(|_| Problem::internal("flush attachment spool"))?;
                file = Some((spool, name, size, prefix, declared));
            }
            "file" => errors.push(FieldError::new("multipart", "file", "duplicate")),
            _ => errors.push(FieldError::new("multipart", &name, "unknown_field")),
        }
    }

    let kind = parent_type
        .as_deref()
        .ok_or("required")
        .and_then(|value| Parent::parse(value, 1, true).map(|_| ()));
    let id = parent_id
        .as_deref()
        .ok_or("required")
        .and_then(|value| wire::record_id(json!(value)));
    if let Err(code) = kind {
        errors.push(FieldError::new("multipart", "parentType", code));
    }
    if let Err(code) = id {
        errors.push(FieldError::new("multipart", "parentId", code));
    }
    match &file {
        None | Some((_, None, _, _, _)) => {
            errors.push(FieldError::new("multipart", "file", "required"))
        }
        Some((_, Some(name), size, _, _)) => {
            if !(1..=255).contains(&name.len()) || *size == 0 {
                errors.push(FieldError::new("multipart", "file", "out_of_range"));
            }
            if matches!(name.as_str(), "." | "..")
                || name
                    .chars()
                    .any(|c| c.is_control() || matches!(c, '/' | '\\'))
            {
                errors.push(FieldError::new("multipart", "file", "invalid_format"));
            }
        }
    }
    if !errors.is_empty() {
        return Err(Problem::fields(Kind::ValidationFailed, errors));
    }
    let (file, name, size, prefix, declared) = file.ok_or_else(|| field("file", "required"))?;
    Ok((
        Parent::parse(
            parent_type.as_deref().expect("validated parent type"),
            id.expect("validated parent ID"),
            true,
        )
        .expect("validated parent"),
        Upload {
            file,
            name: name.expect("validated filename"),
            size,
            media_type: media_type(declared.as_deref(), &prefix)?,
        },
    ))
}
