use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
};
use serde_json::{Map, Value, json};
use sqlx::{FromRow, PgConnection};

use super::{Parent, ParentKind, ParentRef, parent_page};
use crate::{
    AppState,
    auth::SignedIn,
    db::{self, Change, Reference, Versioned},
    directory::Access,
    notifications::{Batch, EventType},
    problem::{Kind, Result},
    wire::{self, Fields, Page},
    work::{self, input, tasks},
};

#[derive(FromRow)]
struct Comment {
    #[sqlx(flatten)]
    versioned: Versioned,
    work_order_id: Option<i64>,
    task_id: Option<i64>,
    author_membership_id: i64,
    author_name: String,
    body: String,
}

const SELECT: &str = "SELECT r.*, u.name AS author_name ";
const FROM: &str = "FROM comments r JOIN memberships m
    ON m.organisation_id = r.organisation_id AND m.id = r.author_membership_id
    JOIN users u ON u.id = m.user_id ";

impl Comment {
    fn id(&self) -> i64 {
        self.versioned.record.id
    }

    fn parent(&self) -> ParentRef {
        ParentRef::from_columns(None, self.work_order_id, self.task_id)
    }

    fn values(&self) -> Value {
        json!({"parent": self.parent().render(), "authorId": self.author_membership_id.to_string()})
    }

    fn render(&self) -> Value {
        let mut value = json!(self.versioned);
        value["parent"] = self.parent().render();
        value["author"] = json!(Reference {
            id: self.author_membership_id,
            name: &self.author_name
        });
        value["body"] = json!(self.body);
        value
    }
}

async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Comment> {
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

async fn target(conn: &mut PgConnection, access: &Access, uri: &Uri) -> Result<(Comment, Parent)> {
    let comment = find(conn, access, wire::path_id(uri, 4, "commentId")?).await?;
    let parent = comment.parent().resolve(conn, access).await?;
    Ok((comment, parent))
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let (mut tx, access) = work::read_scope(&state, &actor, &uri).await?;
    let (parent, pagination) = parent_page(&mut tx, &access, &uri, false).await?;
    let rows = work::page::<Comment>(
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

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = work::write_scope(&state, &actor, request.uri()).await?;
    access.require("contribute")?;
    let mut fields = Fields::new(work::body(request).await?)?;
    let body = fields.required("body", input::description);
    let mut parent = None;
    if let Some(mut nested) = fields.required_object("parent") {
        let kind = nested.required("type", |value| {
            ParentKind::parse(&wire::string(value)?, false)
        });
        let id = nested.required("id", wire::record_id);
        parent = kind.zip(id).map(|(kind, id)| ParentRef { kind, id });
        fields.include(nested);
    }
    fields.finish()?;
    let reference = parent.expect("validated parent");
    let parent = reference
        .resolve(&mut tx, &access)
        .await?
        .lock(&mut tx, &access)
        .await?;
    parent.require_writable(&mut tx, &access).await?;

    let activity = access.activity();
    let id: i64 = sqlx::query_scalar("INSERT INTO comments
        (organisation_id, author_membership_id, work_order_id, task_id, body, created_at, updated_at)
        VALUES ($1, $2, $3, $4, $5, $6, $6) RETURNING id")
        .bind(access.organisation_id).bind(access.id).bind(reference.work_order_id()).bind(reference.task_id())
        .bind(body.expect("validated body")).bind(activity.at).fetch_one(&mut *tx).await?;
    let comment = find(&mut tx, &access, id).await?;
    activity
        .record_work(
            &mut tx,
            "comment",
            id,
            Change::Created(comment.values()),
            parent.ancestry(),
        )
        .await?;
    let order = parent.order.as_ref().expect("comment has a work order");
    let assignees = match &parent.task {
        Some(task) => vec![task.assignee_id()],
        None => tasks::unfinished(&mut tx, &access, order.id())
            .await?
            .iter()
            .map(tasks::Task::assignee_id)
            .collect(),
    };
    let mut batch = Batch::default();
    batch.add(
        EventType::CommentAdded,
        id,
        order,
        parent.task.as_ref(),
        std::iter::once(Some(order.owner_id())).chain(assignees),
    );
    batch.enqueue(&mut tx, &activity).await?;
    tx.commit().await?;
    Ok(db::created(
        format!("/organisations/{}/comments/{id}", access.organisation_id),
        comment.render(),
    ))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let (mut tx, access) = work::write_scope(&state, &actor, request.uri()).await?;
    let (comment, parent) = target(&mut tx, &access, request.uri()).await?;
    let parent = parent.lock(&mut tx, &access).await?;
    let mut comment = find(&mut tx, &access, comment.id()).await?;
    work::guard(comment.author_membership_id == access.id, Kind::Forbidden)?;
    access.require("contribute")?;
    let mut fields = Fields::new(work::body(request).await?)?;
    let version = fields.required("version", wire::version);
    let body = fields.required("body", input::description);
    fields.finish()?;
    comment
        .versioned
        .check(version.expect("validated version"))?;
    parent.require_writable(&mut tx, &access).await?;

    let body = body.expect("validated body");
    if comment.body != body {
        let activity = access.activity();
        sqlx::query("UPDATE comments SET body = $3, version = version + 1, updated_at = $4 WHERE organisation_id = $1 AND id = $2")
            .bind(access.organisation_id).bind(comment.id()).bind(&body).bind(activity.at).execute(&mut *tx).await?;
        activity
            .record_work(
                &mut tx,
                "comment",
                comment.id(),
                Change::Updated {
                    action: "updated",
                    before: Map::new(),
                    after: Map::new(),
                },
                parent.ancestry(),
            )
            .await?;
        comment.body = body;
        comment.versioned.version += 1;
        comment.versioned.record.updated_at = activity.at;
    }
    tx.commit().await?;
    Ok(Json(comment.render()))
}

pub async fn delete(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<StatusCode> {
    let (mut tx, access) = work::write_scope(&state, &actor, &uri).await?;
    let (comment, parent) = target(&mut tx, &access, &uri).await?;
    let parent = parent.lock(&mut tx, &access).await?;
    let comment = find(&mut tx, &access, comment.id()).await?;
    work::guard(
        comment.author_membership_id == access.id || access.grants("manage_work_orders"),
        Kind::Forbidden,
    )?;
    comment.versioned.check(wire::delete_version(&uri)?)?;
    parent.require_writable(&mut tx, &access).await?;
    sqlx::query("DELETE FROM comments WHERE organisation_id = $1 AND id = $2")
        .bind(access.organisation_id)
        .bind(comment.id())
        .execute(&mut *tx)
        .await?;
    access
        .activity()
        .record_work(
            &mut tx,
            "comment",
            comment.id(),
            Change::Deleted(comment.values()),
            parent.ancestry(),
        )
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
