use laravel::Result;
use laravel::axum::{extract::Request, http::Uri};
use laravel::time::civil::Date;
use serde_json::Value;
use uuid::{Uuid, Version};

use crate::problem::{Field, Problem};

use super::{Fields, Page, checked, json, no_query, positive_id};

pub const COMMENT_PARENTS: &[&str] = &["work_order", "task"];
pub const ATTACHMENT_PARENTS: &[&str] = &["project", "work_order", "task"];
pub const ACTIVITY_TYPES: &[&str] = &[
    "organisation",
    "membership",
    "role",
    "customer",
    "project",
    "work_order",
    "task",
    "comment",
    "attachment",
    "report",
];
pub const REPORT_STATES: &[&str] = &["queued", "running", "ready", "failed"];

pub struct ParentInput {
    pub kind: String,
    pub id: i64,
}

fn parent_field(name: &str, value: &str, types: &[&str]) -> std::result::Result<(), &'static str> {
    match name {
        "parentType" if types.contains(&value) => Ok(()),
        "parentType" => Err("invalid_value"),
        "parentId" if positive_id(value).is_some() => Ok(()),
        "parentId" => Err("invalid_format"),
        _ => Err("unknown_field"),
    }
}

impl ParentInput {
    pub fn query(uri: &Uri, types: &[&str]) -> Result<Self> {
        let fields = super::query_for(uri, Some(&["parentId", "parentType"]), |name, value| {
            parent_field(name, value, types)
        })?;
        let mut required = Vec::new();
        for name in ["parentId", "parentType"] {
            if !fields.contains_key(name) {
                required.push(Field::new("query", name, "required"));
            }
        }
        if !required.is_empty() {
            return Err(Problem::Parameters.with_fields(required));
        }
        Ok(Self {
            kind: fields["parentType"].clone(),
            id: positive_id(&fields["parentId"]).unwrap(),
        })
    }

    pub fn page(uri: &Uri, types: &[&str]) -> Result<Page> {
        Ok(Page::with_filters(uri, |name, value| parent_field(name, value, types))?.0)
    }
}

pub async fn comment_create(request: Request) -> Result<(ParentInput, String)> {
    no_query(request.uri())?;
    let mut fields = Fields::new(json(request).await?, "", &["parent", "body"]);
    let parent = match fields.take("parent", true) {
        Some(Value::Object(parent)) => {
            let mut parent = Fields::new(parent, "/parent", &["type", "id"]);
            let kind = parent.choice("type", true, COMMENT_PARENTS);
            let id = parent
                .take("id", true)
                .and_then(|value| parent.id_value("id", value));
            fields.errors.extend(parent.finish().await?);
            kind.zip(id).map(|(kind, id)| ParentInput { kind, id })
        }
        Some(_) => {
            fields.error("parent", "invalid_type");
            None
        }
        None => None,
    };
    let body = comment_body(&mut fields);
    checked(fields).await?;
    Ok((parent.unwrap(), body.unwrap()))
}

pub async fn comment_patch(request: Request) -> Result<(i32, String)> {
    no_query(request.uri())?;
    let mut fields = Fields::new(json(request).await?, "", &["version", "body"]);
    let version = fields.version();
    let body = comment_body(&mut fields);
    checked(fields).await?;
    Ok((version.unwrap(), body.unwrap()))
}

fn comment_body(fields: &mut Fields) -> Option<String> {
    let value = fields.take("body", true)?;
    fields.normalise_multiline("body", value, 4000)
}

pub struct ReportInput {
    pub key: String,
    pub from: Date,
    pub to: Date,
    pub project: Option<i64>,
}

impl ReportInput {
    pub async fn read(request: Request) -> Result<Self> {
        no_query(request.uri())?;
        let mut keys = request.headers().get_all("Idempotency-Key").iter();
        let key = keys
            .next()
            .ok_or_else(|| Problem::Parameters.field("header", "Idempotency-Key", "required"))?;
        Problem::Parameters
            .require(keys.next().is_none())
            .map_err(|_| Problem::Parameters.field("header", "Idempotency-Key", "duplicate"))?;
        if key.as_bytes().contains(&b',') {
            return Err(Problem::Parameters.field("header", "Idempotency-Key", "duplicate"));
        }
        let key = key
            .to_str()
            .ok()
            .and_then(|raw| {
                let key = Uuid::parse_str(raw).ok()?;
                (key.get_version() == Some(Version::Random)
                    && key.get_variant() == uuid::Variant::RFC4122
                    && key.to_string() == raw)
                    .then(|| raw.to_owned())
            })
            .ok_or_else(|| {
                Problem::Parameters.field("header", "Idempotency-Key", "invalid_format")
            })?;
        let mut fields = Fields::new(
            json(request).await?,
            "",
            &["fromDate", "toDate", "projectId"],
        );
        let from = required_date(&mut fields, "fromDate");
        let to = required_date(&mut fields, "toDate");
        if let (Some(from), Some(to)) = (from, to) {
            let days = from
                .until(to)
                .map(|span| span.get_days())
                .unwrap_or(i32::MAX);
            if days < 0 {
                fields.error("toDate", "invalid_combination");
            } else if days > 365 {
                fields.error("toDate", "out_of_range");
            }
        }
        let project = match fields.take("projectId", false) {
            Some(value) if !value.is_null() => fields.id_value("projectId", value),
            _ => None,
        };
        checked(fields).await?;
        Ok(Self {
            key,
            from: from.unwrap(),
            to: to.unwrap(),
            project,
        })
    }
}

fn required_date(fields: &mut Fields, name: &str) -> Option<Date> {
    let value = fields.string(name, true)?;
    let date = super::work::calendar_date(&value);
    if date.is_none() {
        fields.error(name, "invalid_format");
    }
    date
}

pub async fn mark_read(request: Request) -> Result<()> {
    no_query(request.uri())?;
    let mut fields = Fields::new(json(request).await?, "", &["read"]);
    match fields.take("read", true) {
        Some(Value::Bool(true)) | None => {}
        Some(Value::Bool(false)) => fields.error("read", "invalid_value"),
        Some(_) => fields.error("read", "invalid_type"),
    }
    checked(fields).await
}
