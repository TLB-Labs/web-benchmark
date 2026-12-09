use axum::{
    Json,
    extract::{FromRequest, Multipart, Request, State},
    http::{StatusCode, Uri, header},
    response::Response,
};
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};
use tokio::{fs::File, io::AsyncWriteExt};

use super::{Parent, ParentKind, ParentRef, parent_page};
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Change, Record, Reference},
    directory::Access,
    jobs, objects,
    problem::{FieldError, Kind, Problem, Result},
    wire::{self, Page},
    work,
};

const MAX_FILE: usize = 10_000_000;
const MAX_PARENT_FIELD: usize = 64;

#[derive(FromRow)]
struct Attachment {
    #[sqlx(flatten)]
    record: Record,
    project_id: Option<i64>,
    work_order_id: Option<i64>,
    task_id: Option<i64>,
    uploader_membership_id: i64,
    uploader_name: String,
    object_key: String,
    file_name: String,
    media_type: String,
    size_bytes: i32,
}

const SELECT: &str = "SELECT r.*, u.name AS uploader_name ";
const FROM: &str = "FROM attachments r JOIN memberships m
    ON m.organisation_id = r.organisation_id AND m.id = r.uploader_membership_id
    JOIN users u ON u.id = m.user_id ";

impl Attachment {
    fn parent(&self) -> ParentRef {
        ParentRef::from_columns(self.project_id, self.work_order_id, self.task_id)
    }

    fn values(&self) -> Value {
        json!({
            "parent": self.parent().render(), "uploaderId": self.uploader_membership_id.to_string(),
            "fileName": self.file_name, "mediaType": self.media_type, "sizeBytes": self.size_bytes,
        })
    }

    fn render(&self) -> Value {
        let mut value = json!(self.record);
        value["parent"] = self.parent().render();
        value["uploader"] = json!(Reference {
            id: self.uploader_membership_id,
            name: &self.uploader_name
        });
        value["fileName"] = json!(self.file_name);
        value["mediaType"] = json!(self.media_type);
        value["sizeBytes"] = json!(self.size_bytes);
        value
    }
}

async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Attachment> {
    let mut query = work::Query::new(SELECT);
    query
        .push(FROM)
        .push(" WHERE r.organisation_id = ")
        .push_bind(access.organisation_id)
        .push(" AND r.id = ")
        .push_bind(id);
    query
        .build_query_as()
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

async fn target(
    conn: &mut PgConnection,
    access: &Access,
    uri: &Uri,
) -> Result<(Attachment, Parent)> {
    let attachment = find(conn, access, wire::path_id(uri, 4, "attachmentId")?).await?;
    let parent = attachment.parent().resolve(conn, access).await?;
    Ok((attachment, parent))
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let (parent, pagination) = parent_page(&mut tx, &access, &uri, true).await?;
    let rows = work::page::<Attachment>(
        &mut tx,
        &pagination,
        SELECT,
        |query| {
            query.push(FROM);
            parent.filter(query, access.organisation_id);
        },
        " ORDER BY r.created_at DESC, r.id::text COLLATE \"C\"",
    )
    .await?;
    tx.commit().await?;
    Ok(Json(rows.map(|row| row.render())))
}

struct Upload {
    file: File,
    name: String,
    media_type: &'static str,
    size: usize,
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

async fn parse(request: Request) -> Result<(ParentRef, Upload)> {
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
    while let Some(mut part) = multipart
        .next_field()
        .await
        .map_err(|_| Kind::MalformedRequest)?
    {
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
                while let Some(chunk) = part.chunk().await.map_err(|_| Kind::MalformedRequest)? {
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
                while let Some(chunk) = part.chunk().await.map_err(|_| Kind::MalformedRequest)? {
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
        .and_then(|value| ParentKind::parse(value, true));
    let id = parent_id
        .as_deref()
        .ok_or("required")
        .and_then(|value| wire::positive_id(value).ok_or("invalid_format"));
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
        ParentRef {
            kind: kind.expect("validated parent type"),
            id: id.expect("validated parent ID"),
        },
        Upload {
            file,
            name: name.expect("validated filename"),
            size,
            media_type: media_type(declared.as_deref(), &prefix)?,
        },
    ))
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let uri = request.uri().clone();
    let (tx, access) = work::read_scope(&state, &actor, &uri).await?;
    access.require("contribute")?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    let (reference, mut upload) = parse(request).await?;

    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    access.require("contribute")?;
    reference
        .resolve(&mut tx, &access)
        .await?
        .require_writable(&mut tx, &access)
        .await?;
    tx.commit().await?;
    let key = objects::key("attachments")?;
    objects::put(
        &state.objects,
        &key,
        &mut upload.file,
        upload.size as u64,
        upload.media_type,
    )
    .await?;

    let (mut tx, access) = work::write_scope(&state, &actor, &uri).await?;
    access.require("contribute")?;
    let parent = reference
        .resolve(&mut tx, &access)
        .await?
        .lock(&mut tx, &access)
        .await?;
    parent.require_writable(&mut tx, &access).await?;
    let activity = access.activity();
    let id: i64 = sqlx::query_scalar(
        "INSERT INTO attachments
        (organisation_id, uploader_membership_id, project_id, work_order_id, task_id,
         object_key, file_name, media_type, size_bytes, created_at, updated_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $10) RETURNING id",
    )
    .bind(access.organisation_id)
    .bind(access.id)
    .bind(reference.project_id())
    .bind(reference.work_order_id())
    .bind(reference.task_id())
    .bind(key)
    .bind(upload.name)
    .bind(upload.media_type)
    .bind(upload.size as i32)
    .bind(activity.at)
    .fetch_one(&mut *tx)
    .await?;
    let attachment = find(&mut tx, &access, id).await?;
    activity
        .record_work(
            &mut tx,
            "attachment",
            id,
            Change::Created(attachment.values()),
            parent.ancestry(),
        )
        .await?;
    tx.commit().await?;
    Ok(db::created(
        format!("/organisations/{}/attachments/{id}", access.organisation_id),
        attachment.render(),
    ))
}

fn disposition(name: &str) -> String {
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
    let fallback = if matches!(fallback.trim_matches(' '), "" | "." | "..") {
        "attachment"
    } else {
        &fallback
    };
    let encoded = percent_encoding::percent_encode(name.as_bytes(), RFC8187);
    format!("attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}")
}

const RFC8187: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
    .remove(b'!')
    .remove(b'#')
    .remove(b'$')
    .remove(b'&')
    .remove(b'+')
    .remove(b'-')
    .remove(b'.')
    .remove(b'^')
    .remove(b'_')
    .remove(b'`')
    .remove(b'|')
    .remove(b'~');

pub async fn download(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Response> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let (attachment, _) = target(&mut tx, &access, &uri).await?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    objects::download(
        &state.objects,
        &attachment.object_key,
        &attachment.media_type,
        &disposition(&attachment.file_name),
    )
    .await
}

pub async fn delete(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<StatusCode> {
    let (mut tx, access) = work::write_scope(&state, &actor, &uri).await?;
    let (attachment, parent) = target(&mut tx, &access, &uri).await?;
    let parent = parent.lock(&mut tx, &access).await?;
    let attachment = find(&mut tx, &access, attachment.record.id).await?;
    work::guard(
        attachment.uploader_membership_id == access.id || access.grants("manage_work_orders"),
        Kind::Forbidden,
    )?;
    wire::no_query(&uri)?;
    parent.require_writable(&mut tx, &access).await?;
    let id = attachment.record.id;
    sqlx::query("DELETE FROM attachments WHERE organisation_id = $1 AND id = $2")
        .bind(access.organisation_id)
        .bind(id)
        .execute(&mut *tx)
        .await?;
    access
        .activity()
        .record_work(
            &mut tx,
            "attachment",
            id,
            Change::Deleted(attachment.values()),
            parent.ancestry(),
        )
        .await?;
    jobs::enqueue(&mut tx, jobs::Job::DeleteFile(attachment.object_key)).await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
