use std::fmt::Write as _;

use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::db::Builder;
use laravel::http::{Request as FormRequest, Response, UploadedFile};
use laravel::model::model;
use laravel::time::Timestamp;
use laravel::validation::{Validate, ValidationError};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::io::AsyncReadExt;

use crate::clock::{command_time, instant};
use crate::directory::{Ancestry, Member, get_page, page_json, record_with_ancestry, reference};
use crate::jobs::DeleteStoredFile;
use crate::models::User;
use crate::objects;
use crate::problem::{Field, Problem, empty, json_response};
use crate::wire::{
    self,
    contributions::{ATTACHMENT_PARENTS, ParentInput},
};

use super::models::Task;
use super::parents::{ContributionPolicy, Parent, VisibleParent};
use super::{created, read, reads::member_names, required, write};

const MAX_FILE_BYTES: u64 = 10_000_000;

#[model]
pub struct Attachment {
    pub id: i64,
    pub organisation_id: i64,
    pub uploader_membership_id: i64,
    pub project_id: Option<i64>,
    pub work_order_id: Option<i64>,
    pub task_id: Option<i64>,
    pub object_key: String,
    pub file_name: String,
    pub media_type: String,
    pub size_bytes: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Attachment {
    fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    fn parent(&self) -> Parent {
        Parent::from_columns(self.project_id, self.work_order_id, self.task_id)
    }

    fn values(&self) -> Value {
        json!({"parent": self.parent().json(), "uploaderId": self.uploader_membership_id.to_string(),
            "fileName": self.file_name, "mediaType": self.media_type, "sizeBytes": self.size_bytes})
    }

    fn json(&self, name: &str) -> Value {
        json!({
            "id": self.id.to_string(), "parent": self.parent().json(),
            "uploader": reference(self.uploader_membership_id, name),
            "fileName": self.file_name, "mediaType": self.media_type, "sizeBytes": self.size_bytes,
            "createdAt": instant(self.created_at), "updatedAt": instant(self.updated_at),
        })
    }
}

#[derive(Deserialize, Validate)]
#[validate(anyone)]
#[serde(rename_all = "camelCase")]
struct AttachmentForm {
    parent_type: Option<String>,
    parent_id: Option<String>,
    file: Option<UploadedFile>,
}

struct Upload {
    parent: Parent,
    file: UploadedFile,
    media_type: String,
}

impl Upload {
    async fn read(request: Request) -> Result<Self> {
        wire::no_query(request.uri())?;
        let mut media_types = request.headers().get_all("content-type").iter();
        let content_type = media_types.next().and_then(|value| value.to_str().ok());
        let multipart = content_type.is_some_and(|value| {
            value
                .split(';')
                .next()
                .unwrap_or_default()
                .trim()
                .eq_ignore_ascii_case("multipart/form-data")
        });
        Problem::MediaType.require(multipart && media_types.next().is_none())?;
        let mut request = FormRequest::from_http(request);
        request.load_input().await?;
        let form: AttachmentForm = request.validate().await.map_err(|error| match error {
            ValidationError::Failed(error) => error,
            ValidationError::Invalid(report) => Problem::Validation.with_fields(
                report
                    .errors()
                    .keys()
                    .map(|name| {
                        let code = if name == "file" {
                            "required"
                        } else {
                            "invalid_type"
                        };
                        Field::new("multipart", name, code)
                    })
                    .collect(),
            ),
        })?;
        let mut errors = Vec::new();
        for (name, value) in [
            ("parentType", &form.parent_type),
            ("parentId", &form.parent_id),
        ] {
            if value
                .as_deref()
                .is_some_and(|value| value.contains('\u{fffd}'))
            {
                // The standard parser decodes invalid UTF-8 lossily. Neither field permits this scalar.
                return Err(Problem::Malformed.into());
            }
            if value.is_none() {
                errors.push(Field::new("multipart", name, "required"));
            }
        }
        let kind = form
            .parent_type
            .as_deref()
            .filter(|kind| ATTACHMENT_PARENTS.contains(kind));
        if form.parent_type.is_some() && kind.is_none() {
            errors.push(Field::new("multipart", "parentType", "invalid_value"));
        }
        let id = form.parent_id.as_deref().and_then(wire::positive_id);
        if form.parent_id.is_some() && id.is_none() {
            errors.push(Field::new("multipart", "parentId", "invalid_format"));
        }
        if let Some(file) = form.file.as_ref() {
            Problem::AttachmentTooLarge.require(file.size() <= MAX_FILE_BYTES)?;
            let name = file.client_name();
            if file.size() == 0 || name.is_empty() || name.len() > 255 {
                errors.push(Field::new("multipart", "file", "out_of_range"));
            } else if matches!(name, "." | "..")
                || name.contains(['/', '\\'])
                || name.chars().any(char::is_control)
            {
                errors.push(Field::new("multipart", "file", "invalid_format"));
            }
        } else {
            errors.push(Field::new("multipart", "file", "required"));
        }
        if !errors.is_empty() {
            return Err(Problem::Validation.with_fields(errors));
        }
        let parent = Parent::from_input(kind.unwrap(), id.unwrap());
        let file = form.file.unwrap();
        let media_type = check_media(&file).await?;
        Ok(Self {
            parent,
            file,
            media_type,
        })
    }
}

async fn check_media(file: &UploadedFile) -> Result<String> {
    let media: mime::Mime = file
        .client_content_type()
        .and_then(|kind| kind.parse().ok())
        .ok_or(Problem::MediaType)?;
    let kind = media.essence_str();
    let text = matches!(kind, "text/plain" | "text/csv");
    Problem::MediaType
        .require(text || matches!(kind, "application/pdf" | "image/jpeg" | "image/png"))?;
    let parameters: Vec<_> = media.params().collect();
    Problem::MediaType.require(
        parameters.is_empty()
            || (text
                && parameters.len() == 1
                && parameters[0].0 == mime::CHARSET
                && parameters[0].1.as_str().eq_ignore_ascii_case("utf-8")),
    )?;
    let mut prefix = [0; 8];
    let size = file.size().min(prefix.len() as u64) as usize;
    tokio::fs::File::open(file.path())
        .await
        .map_err(|_| Problem::Internal)?
        .read_exact(&mut prefix[..size])
        .await
        .map_err(|_| Problem::Internal)?;
    let signature = [
        (&b"%PDF-"[..], "application/pdf"),
        (&b"\xff\xd8\xff"[..], "image/jpeg"),
        (&b"\x89PNG\r\n\x1a\n"[..], "image/png"),
    ]
    .into_iter()
    .find_map(|(magic, media)| prefix[..size].starts_with(magic).then_some(media));
    Problem::MediaType.require(signature.map_or(text, |detected| detected == kind))?;
    Ok(kind.to_owned())
}

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let input = ParentInput::query(request.uri(), ATTACHMENT_PARENTS)?;
        let parent = Parent::from_input(&input.kind, input.id);
        parent.resolve(&actor).await?;
        let page = ParentInput::page(request.uri(), ATTACHMENT_PARENTS)?;
        let organisation = actor.membership.organisation_id;
        let query = Attachment::in_organisation(organisation).filter(match parent {
            Parent::Project(id) => Attachment::project_id.eq(id),
            Parent::WorkOrder(id) => Attachment::work_order_id.eq(id),
            Parent::Task(id) => Attachment::task_id.eq(id),
        });
        let (rows, total) = get_page(query, &page).await?;
        let names = member_names(
            organisation,
            rows.iter().map(|row| row.uploader_membership_id),
        )
        .await?;
        let items = rows
            .into_iter()
            .map(|row| {
                Ok(row.json(
                    names
                        .get(&row.uploader_membership_id)
                        .ok_or(Problem::Internal)?,
                ))
            })
            .collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    let actor = Member::active(&user, organisation).await?;
    actor.authorize(ContributionPolicy::contribute, ()).await?;
    let upload = Upload::read(request).await?;
    let parent = upload.parent;
    // Validate before the transfer, then lock and recheck for the metadata commit.
    laravel::db::transaction(async |_| {
        crate::directory::read_snapshot().await?;
        let actor = Member::active(&user, organisation).await?;
        actor.authorize(ContributionPolicy::contribute, ()).await?;
        parent.resolve(&actor).await?.writable(organisation).await
    })
    .await?;
    let extension = match upload.media_type.as_str() {
        "application/pdf" => "pdf",
        "image/jpeg" => "jpg",
        "image/png" => "png",
        "text/plain" => "txt",
        "text/csv" => "csv",
        _ => unreachable!("validated attachment media type"),
    };
    let key = format!("{}.{extension}", objects::new_key("attachments"));
    objects::write(&key, upload.file.path()).await?;
    laravel::db::transaction(async |_| {
        super::share_organisation(organisation).await?;
        let actor = Member::active(&user, organisation).await?;
        actor.authorize(ContributionPolicy::contribute, ()).await?;
        let target = parent.resolve(&actor).await?.lock(&actor).await?;
        target.writable(organisation).await?;
        let now = command_time();
        let (project, order, task) = parent.columns();
        let attachment = Attachment::create()
            .organisation_id(organisation)
            .uploader_membership_id(actor.membership.id)
            .project_id(project)
            .work_order_id(order)
            .task_id(task)
            .object_key(key)
            .file_name(upload.file.client_name().to_owned())
            .media_type(upload.media_type)
            .size_bytes(upload.file.size() as i32)
            .created_at(now)
            .updated_at(now)
            .await?;
        record_with_ancestry(
            &actor.membership,
            "created",
            ("attachment", attachment.id),
            now,
            (None, Some(attachment.values())),
            Some(target.ancestry()),
        )
        .await?;
        Ok(created(
            organisation,
            "attachments",
            attachment.id,
            attachment.json(&user.name),
        ))
    })
    .await
}

async fn target(actor: &Member, id: i64) -> Result<(Attachment, VisibleParent)> {
    let attachment = required(
        Attachment::in_organisation(actor.membership.organisation_id),
        id,
    )
    .await?;
    let parent = attachment.parent().resolve(actor).await?;
    Ok((attachment, parent))
}

pub async fn download(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let attachment = read(user, request, |actor, request| async move {
        let (attachment, _) =
            target(&actor, wire::path_id(request.uri(), 4, "attachmentId")?).await?;
        wire::no_query(request.uri())?;
        Ok(attachment)
    })
    .await?;
    objects::download(
        &attachment.object_key,
        &attachment.media_type,
        &disposition(&attachment.file_name),
        Some(attachment.size_bytes as u64),
    )
    .await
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
    let mut encoded = String::new();
    for byte in name.bytes() {
        if byte.is_ascii_alphanumeric() || b"!#$&+-.^_`|~".contains(&byte) {
            encoded.push(char::from(byte));
        } else {
            write!(encoded, "%{byte:02X}").expect("write to string");
        }
    }
    format!("attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}")
}

pub async fn delete(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let (attachment, parent) =
            target(&actor, wire::path_id(request.uri(), 4, "attachmentId")?).await?;
        let parent = parent.lock(&actor).await?;
        let attachment = required(
            Attachment::in_organisation(actor.membership.organisation_id),
            attachment.id,
        )
        .await?;
        actor
            .authorize(
                ContributionPolicy::remove,
                attachment.uploader_membership_id,
            )
            .await?;
        wire::no_query(request.uri())?;
        parent.writable(attachment.organisation_id).await?;
        remove(&actor, attachment, parent.ancestry(), command_time()).await?;
        Ok(empty(204))
    })
    .await
}

pub async fn delete_for_task(actor: &Member, task: &Task, now: Timestamp) -> Result<()> {
    let parent = Parent::Task(task.id);
    let attachments = Attachment::in_organisation(task.organisation_id)
        .filter(Attachment::task_id.eq(task.id))
        .order_by(Attachment::id.asc())
        .get()
        .await?;
    for attachment in attachments {
        remove(
            actor,
            attachment,
            parent.ancestry(Some(task.work_order_id)),
            now,
        )
        .await?;
    }
    Ok(())
}

async fn remove(
    actor: &Member,
    attachment: Attachment,
    ancestry: Ancestry,
    now: Timestamp,
) -> Result<()> {
    Attachment::in_organisation(attachment.organisation_id)
        .filter(Attachment::id.eq(attachment.id))
        .delete()
        .await?;
    record_with_ancestry(
        &actor.membership,
        "deleted",
        ("attachment", attachment.id),
        now,
        (Some(attachment.values()), None),
        Some(ancestry),
    )
    .await?;
    DeleteStoredFile {
        key: attachment.object_key,
    }
    .dispatch()
    .await?;
    Ok(())
}
