use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
    routing::get,
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ActiveModelTrait, ColumnTrait, DatabaseTransaction, EntityTrait, QueryFilter, QueryOrder, Set,
    sea_query::Expr,
};
use serde_json::{Value, json};

use super::{Parent, VisibleParent, parent_page, upload};
use crate::{
    activity::Activity,
    auth::SignedIn,
    controllers,
    directory::{self, MembershipAccess},
    jobs,
    models::attachment,
    objects,
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Page},
    work::{self, views},
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/attachments",
            get(index).post(create),
        )
        .add(
            "/organisations/{organisationId}/attachments/{attachmentId}",
            get(download).delete(delete),
        )
}

fn parent(row: &attachment::Model) -> Parent {
    Parent::from_columns(row.project_id, row.work_order_id, row.task_id)
}

pub(in crate::controllers) fn values(row: &attachment::Model) -> Value {
    json!({
        "parent": parent(row).render(), "uploaderId": row.uploader_membership_id.to_string(),
        "fileName": row.file_name, "mediaType": row.media_type, "sizeBytes": row.size_bytes,
    })
}

fn render(row: &attachment::Model, uploader: &Value) -> Value {
    responses::record(
        row.id,
        row.created_at,
        row.updated_at,
        json!({
            "parent": parent(row).render(), "uploader": uploader, "fileName": row.file_name,
            "mediaType": row.media_type, "sizeBytes": row.size_bytes,
        }),
    )
}

async fn target(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    uri: &Uri,
) -> Result<(attachment::Model, VisibleParent)> {
    let row = attachment::Entity::find_by_id(wire::path_id(uri, 4, "attachmentId")?)
        .filter(attachment::Column::OrganisationId.eq(access.membership.organisation_id))
        .one(db)
        .await?
        .ok_or(Kind::NotFound)?;
    let parent = parent(&row).visible(db, access).await?;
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
    let (parent, page) = parent_page(&tx, &access, &uri, true).await?;
    let column = match parent {
        Parent::Project(_) => attachment::Column::ProjectId,
        Parent::WorkOrder(_) => attachment::Column::WorkOrderId,
        Parent::Task(_) => attachment::Column::TaskId,
    };
    let query = attachment::Entity::find()
        .filter(attachment::Column::OrganisationId.eq(organisation))
        .filter(column.eq(parent.id()));
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
        .order_by_desc(attachment::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"attachments.id::text COLLATE "C""#))
        .all(&tx)
        .await?;
    let uploaders = views::membership_references(
        &tx,
        organisation,
        rows.iter().map(|row| row.uploader_membership_id),
    )
    .await?;
    let items = rows
        .iter()
        .map(|row| {
            Ok(render(
                row,
                views::membership_reference(&uploaders, row.uploader_membership_id)?,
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
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    work::allowed(access.allows("contribute"))?;
    wire::no_query(request.uri())?;
    tx.commit().await?;
    let (reference, upload) = upload::parse(request).await?;

    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    work::allowed(access.allows("contribute"))?;
    reference
        .visible(&tx, &access)
        .await?
        .check_writable(&tx, organisation)
        .await?;
    tx.commit().await?;
    let key = objects::key("attachments");
    objects::put(&ctx, &key, upload.media_type, upload.file).await?;

    let (tx, _, access) = controllers::begin_write(&ctx.db, organisation, &actor).await?;
    work::allowed(access.allows("contribute"))?;
    let parent = reference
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
    let row = attachment::ActiveModel {
        organisation_id: Set(organisation),
        uploader_membership_id: Set(command.actor_id),
        project_id: Set(if let Parent::Project(id) = reference {
            Some(id)
        } else {
            None
        }),
        work_order_id: Set(if let Parent::WorkOrder(id) = reference {
            Some(id)
        } else {
            None
        }),
        task_id: Set(if let Parent::Task(id) = reference {
            Some(id)
        } else {
            None
        }),
        object_key: Set(key),
        file_name: Set(upload.name),
        media_type: Set(upload.media_type.to_owned()),
        size_bytes: Set(upload.size as i32),
        created_at: Set(command.at),
        updated_at: Set(command.at),
        ..Default::default()
    }
    .insert(&tx)
    .await?;
    parent
        .activity(command)
        .created("attachment", row.id, values(&row))
        .await?;
    let people =
        views::membership_references(&tx, organisation, [row.uploader_membership_id]).await?;
    let body = render(
        &row,
        views::membership_reference(&people, row.uploader_membership_id)?,
    );
    tx.commit().await?;
    Ok(responses::created(
        format!("/organisations/{organisation}/attachments/{}", row.id),
        body,
    ))
}

async fn download(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<Response> {
    let organisation = controllers::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let (row, _) = target(&tx, &access, &uri).await?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    objects::download(
        &ctx,
        &row.object_key,
        &row.media_type,
        objects::attachment_disposition(&row.file_name),
        Some(row.size_bytes),
    )
    .await
}

async fn delete(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<StatusCode> {
    let organisation = controllers::organisation_id(&uri)?;
    let (tx, _, access) = controllers::begin_write(&ctx.db, organisation, &actor).await?;
    let (row, parent) = target(&tx, &access, &uri).await?;
    let parent = parent.lock(&tx, &access).await?;
    let row = attachment::Entity::find_by_id(row.id)
        .filter(attachment::Column::OrganisationId.eq(organisation))
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;
    work::allowed(
        row.uploader_membership_id == access.membership.id || access.allows("manage_work_orders"),
    )?;
    wire::no_query(&uri)?;
    parent.check_writable(&tx, organisation).await?;
    let command = Activity::new(
        &tx,
        organisation,
        access.membership.id,
        repository::command_time(),
    );
    attachment::Entity::delete_many()
        .filter(attachment::Column::OrganisationId.eq(organisation))
        .filter(attachment::Column::Id.eq(row.id))
        .exec(&tx)
        .await?;
    parent
        .activity(command)
        .deleted("attachment", row.id, values(&row))
        .await?;
    tx.commit().await?;
    jobs::delete_files(&ctx, vec![row.object_key]).await;
    Ok(StatusCode::NO_CONTENT)
}
