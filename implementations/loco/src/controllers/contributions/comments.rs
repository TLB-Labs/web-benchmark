use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
    routing::{get, patch},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ActiveModelTrait, ColumnTrait, DatabaseTransaction, EntityTrait, QueryFilter, QueryOrder,
    QuerySelect, Set,
};
use serde_json::{Value, json};

use super::{Parent, VisibleParent, parent_page};
use crate::{
    activity::Activity,
    auth::SignedIn,
    controllers,
    directory::{self, MembershipAccess},
    models::{comment, task},
    notifications::{Batch, EventType},
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Fields, Page},
    work::{self, views},
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/comments",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/comments/{commentId}",
            patch(update).delete(delete),
        )
}

fn parent(row: &comment::Model) -> Parent {
    Parent::from_columns(None, row.work_order_id, row.task_id)
}

fn values(row: &comment::Model) -> Value {
    json!({"parent": parent(row).render(), "authorId": row.author_membership_id.to_string()})
}

fn render(row: &comment::Model, author: &Value) -> Value {
    responses::versioned(
        row.id,
        row.version,
        row.created_at,
        row.updated_at,
        json!({
            "parent": parent(row).render(), "author": author, "body": row.body,
        }),
    )
}

async fn show(db: &DatabaseTransaction, row: &comment::Model) -> Result<Value> {
    let authors =
        views::membership_references(db, row.organisation_id, [row.author_membership_id]).await?;
    Ok(render(
        row,
        views::membership_reference(&authors, row.author_membership_id)?,
    ))
}

async fn target(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    uri: &Uri,
) -> Result<(comment::Model, VisibleParent)> {
    let query = comment::Entity::find_by_id(wire::path_id(uri, 4, "commentId")?)
        .filter(comment::Column::OrganisationId.eq(access.membership.organisation_id));
    let row = query.clone().one(db).await?.ok_or(Kind::NotFound)?;
    let parent = parent(&row)
        .visible(db, access)
        .await?
        .lock(db, access)
        .await?;
    let row = query.one(db).await?.ok_or(Kind::NotFound)?;
    Ok((row, parent))
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = controllers::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let (parent, page) = parent_page(&tx, &access, &uri, false).await?;
    let column = match parent {
        Parent::WorkOrder(_) => comment::Column::WorkOrderId,
        Parent::Task(_) => comment::Column::TaskId,
        Parent::Project(_) => unreachable!("comments require a work order or task"),
    };
    let query = comment::Entity::find()
        .filter(comment::Column::OrganisationId.eq(organisation))
        .filter(column.eq(parent.id()));
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .order_by_desc(comment::Column::CreatedAt)
        .order_by_asc(sea_orm::sea_query::Expr::cust(
            r#"comments.id::text COLLATE "C""#,
        ))
        .all(&tx)
        .await?;
    let authors = views::membership_references(
        &tx,
        organisation,
        rows.iter().map(|row| row.author_membership_id),
    )
    .await?;
    let items = rows
        .iter()
        .map(|row| {
            Ok(render(
                row,
                views::membership_reference(&authors, row.author_membership_id)?,
            ))
        })
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = controllers::organisation_id(request.uri())?;
    let (tx, _, access) = controllers::begin_write(&ctx.db, organisation, &actor).await?;
    work::allowed(access.allows("contribute"))?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let body = fields.required("body", |value| wire::multiline(value, 4000));
    let mut parent = None;
    if let Some(mut nested) = fields.required_object("parent") {
        let kind = nested.required("type", |value| wire::choice(value, &["work_order", "task"]));
        let id = nested.required("id", wire::record_id);
        parent = kind
            .zip(id)
            .and_then(|(kind, id)| Parent::parse(&kind, id, false).ok());
        fields.include(nested);
    }
    fields.finish()?;
    let parent = parent
        .expect("validated parent")
        .visible(&tx, &access)
        .await?
        .lock(&tx, &access)
        .await?;
    parent.check_writable(&tx, organisation).await?;
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    let order = parent.order.as_ref().expect("comment work order");
    let row = comment::ActiveModel {
        organisation_id: Set(organisation),
        author_membership_id: Set(command.actor_id),
        work_order_id: Set(parent.task.is_none().then_some(order.id)),
        task_id: Set(parent.task.as_ref().map(|task| task.id)),
        body: Set(body.expect("validated body")),
        version: Set(1),
        created_at: Set(command.at),
        updated_at: Set(command.at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    parent
        .activity(command)
        .created("comment", row.id, values(&row))
        .await?;
    let assignees = match &parent.task {
        Some(task) => vec![task.assignee_membership_id],
        None => {
            work::order_tasks(order)
                .filter(task::Column::State.is_in(work::UNFINISHED_TASKS.iter().copied()))
                .select_only()
                .column(task::Column::AssigneeMembershipId)
                .into_tuple::<Option<i64>>()
                .all(&tx)
                .await?
        }
    };
    let mut batch = Batch::default();
    batch.add(
        EventType::CommentAdded,
        row.id,
        order,
        parent.task.as_ref(),
        std::iter::once(Some(order.owner_membership_id)).chain(assignees),
    );
    let body = show(&tx, &row).await?;
    let job = batch.prepare(command).await?;
    tx.commit().await?;
    crate::jobs::notify(&ctx, job).await;
    Ok(responses::created(
        format!("/organisations/{organisation}/comments/{}", row.id),
        body,
    ))
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = controllers::organisation_id(request.uri())?;
    let (tx, _, access) = controllers::begin_write(&ctx.db, organisation, &actor).await?;
    let (mut row, parent) = target(&tx, &access, request.uri()).await?;
    work::allowed(row.author_membership_id == access.membership.id && access.allows("contribute"))?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let body = fields.required("body", |value| wire::multiline(value, 4000));
    let version = fields.required("version", wire::version);
    fields.finish()?;
    repository::check_version(row.version, version.expect("validated version"))?;
    parent.check_writable(&tx, organisation).await?;
    let body = body.expect("validated body");
    if row.body != body {
        let command = Activity::new(
            &tx,
            organisation,
            access.membership.id,
            repository::command_time(),
        );
        let mut edit: comment::ActiveModel = row.into();
        edit.body = Set(body);
        edit.version = Set(version.expect("validated version") + 1);
        edit.updated_at = Set(command.at);
        row = edit.update(&tx).await?;
        parent.activity(command).comment_edited(row.id).await?;
    }
    let body = show(&tx, &row).await?;
    tx.commit().await?;
    Ok(Json(body))
}

async fn delete(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<StatusCode> {
    let organisation = controllers::organisation_id(&uri)?;
    let (tx, _, access) = controllers::begin_write(&ctx.db, organisation, &actor).await?;
    let (row, parent) = target(&tx, &access, &uri).await?;
    work::allowed(
        row.author_membership_id == access.membership.id || access.allows("manage_work_orders"),
    )?;
    repository::check_version(row.version, wire::delete_version(&uri)?)?;
    parent.check_writable(&tx, organisation).await?;
    comment::Entity::delete_many()
        .filter(comment::Column::OrganisationId.eq(organisation))
        .filter(comment::Column::Id.eq(row.id))
        .exec(&tx)
        .await?;
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    parent
        .activity(command)
        .deleted("comment", row.id, values(&row))
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
