use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::Response,
    routing::{get, patch},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, EntityTrait, PaginatorTrait, QueryFilter, QueryOrder, QuerySelect, Set,
    sea_query::Expr,
};
use serde_json::Value;

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory,
    models::role,
    problem::{Kind, Result},
    repository, responses,
    wire::{self, Fields, Page, PageQuery},
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/roles",
            get(list).post(create),
        )
        .add(
            "/organisations/{organisationId}/roles/{roleId}",
            patch(update).delete(remove),
        )
}

async fn list(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let id = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    directory::active(&tx, id, actor.user_id)
        .await?
        .ok_or(Kind::NotFound)?;
    let page = PageQuery::read(&uri, false)?;
    let query = role::Entity::find().filter(role::Column::OrganisationId.eq(id));
    let total = query.clone().count(&tx).await? as i64;
    let roles = query
        .order_by_desc(role::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"roles.id::text COLLATE "C""#))
        .offset(page.offset as u64)
        .limit(page.limit as u64)
        .all(&tx)
        .await?;
    let grants = directory::grants_for_roles(&tx, roles.iter().map(|role| (id, role.id))).await?;
    tx.commit().await?;
    let items = roles
        .iter()
        .map(|role| responses::role(role, &grants[&(id, role.id)]))
        .collect();
    Ok(Json(page.page(items, total)))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    access.require("manage_roles")?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let name = fields.required("name", |value| wire::name(value, 80));
    let grants = fields.permissions(true);
    fields.finish()?;
    let grants = grants.expect("validated grants");
    access.may_delegate(&grants)?;

    let at = repository::command_time();
    let role = directory::insert_role(
        &tx,
        organisation,
        name.expect("validated role name"),
        false,
        &grants,
        at,
    )
    .await?;
    Activity {
        db: &tx,
        organisation_id: organisation,
        actor_id: access.membership.id,
        at,
    }
    .created("role", role.id, responses::role_values(&role, &grants))
    .await?;
    tx.commit().await?;
    Ok(responses::created(
        format!("/organisations/{organisation}/roles/{}", role.id),
        responses::role(&role, &grants),
    ))
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Value>> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let id = wire::path_id(request.uri(), 4, "roleId")?;
    let current = directory::role(&tx, organisation, id).await?;
    access.require("manage_roles")?;
    let current_grants = directory::grants(&tx, organisation, id).await?;
    access.may_delegate(&current_grants)?;

    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["name", "permissions"]);
    let name = fields.optional("name", |value| wire::name(value, 80));
    let grants = fields.permissions(false);
    let version = fields.required("version", wire::version);
    fields.finish()?;
    let grants = grants.unwrap_or_else(|| current_grants.clone());
    access.may_delegate(&grants)?;
    repository::check_version(current.version, version.expect("validated version"))?;
    if current.is_administrator {
        return Err(Kind::LifecycleConflict.into());
    }

    let name = name.unwrap_or_else(|| current.name.clone());
    if name == current.name && grants == current_grants {
        tx.commit().await?;
        return Ok(Json(responses::role(&current, &grants)));
    }
    let at = repository::command_time();
    let before = responses::role_values(&current, &current_grants);
    let mut edit: role::ActiveModel = current.into();
    edit.name = Set(name);
    edit.version = Set(version.expect("validated version") + 1);
    edit.updated_at = Set(at);
    let record = role::Entity::update(edit)
        .validate()?
        .filter(role::Column::OrganisationId.eq(organisation))
        .exec(&tx)
        .await
        .map_err(directory::role_name_conflict)?;
    directory::replace_grants(&tx, &record, &current_grants, &grants, at).await?;
    Activity {
        db: &tx,
        organisation_id: organisation,
        actor_id: access.membership.id,
        at,
    }
    .changed(
        "role",
        id,
        "updated",
        before,
        responses::role_values(&record, &grants),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(responses::role(&record, &grants)))
}

async fn remove(State(ctx): State<AppContext>, actor: SignedIn, uri: Uri) -> Result<StatusCode> {
    let organisation = super::organisation_id(&uri)?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let id = wire::path_id(&uri, 4, "roleId")?;
    let current = directory::role(&tx, organisation, id).await?;
    access.require("manage_roles")?;
    let grants = directory::grants(&tx, organisation, id).await?;
    access.may_delegate(&grants)?;
    repository::check_version(current.version, wire::delete_version(&uri)?)?;
    if current.is_administrator || current.ever_held {
        return Err(Kind::LifecycleConflict.into());
    }
    role::Entity::delete_by_id(id)
        .filter(role::Column::OrganisationId.eq(organisation))
        .exec(&tx)
        .await?;
    Activity {
        db: &tx,
        organisation_id: organisation,
        actor_id: access.membership.id,
        at: repository::command_time(),
    }
    .deleted("role", id, responses::role_values(&current, &grants))
    .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
