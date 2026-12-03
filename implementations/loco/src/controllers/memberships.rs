use std::collections::BTreeMap;

use axum::{
    Json,
    extract::{Request, State},
    http::{StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, patch},
};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, ConnectionTrait, DatabaseTransaction, EntityTrait, PaginatorTrait, QueryFilter,
    Set, Statement, TransactionTrait,
};
use serde_json::{Value, json};

use crate::{
    activity::Activity,
    auth::SignedIn,
    directory,
    models::{membership, organisation, user},
    problem::{Kind, Problem, Result},
    repository, responses,
    wire::{self, Fields, Page, PageQuery},
};

pub fn routes() -> Routes {
    Routes::new()
        .add(
            "/organisations/{organisationId}/memberships",
            get(list).post(create),
        )
        .add(
            "/organisations/{organisationId}/memberships/{membershipId}",
            patch(update),
        )
}

pub async fn mine(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let page = PageQuery::read(&uri, true)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let query = membership::Entity::find().filter(membership::Column::UserId.eq(actor.user_id));
    let (memberships, total) = directory::membership_page(&tx, query, &page).await?;
    let organisations: BTreeMap<_, _> = organisation::Entity::find()
        .filter(
            organisation::Column::Id.is_in(
                memberships
                    .iter()
                    .map(|(member, _, _)| member.organisation_id),
            ),
        )
        .all(&tx)
        .await?
        .into_iter()
        .map(|record| (record.id, record))
        .collect();
    let grants = directory::grants_for_roles(
        &tx,
        memberships
            .iter()
            .map(|(member, _, _)| (member.organisation_id, member.role_id)),
    )
    .await?;
    tx.commit().await?;
    let items = memberships
        .iter()
        .map(|(member, role, user)| {
            let role = role
                .as_ref()
                .ok_or_else(|| Problem::internal("resolve membership role"))?;
            let org = &organisations[&member.organisation_id];
            let mut view = responses::membership(member, role, user.as_ref(), false);
            view["organisation"] = responses::reference(org.id, &org.name);
            view["permissions"] = json!(grants[&(org.id, role.id)]);
            Ok(view)
        })
        .collect::<Result<_>>()?;
    Ok(Json(page.page(items, total)))
}

async fn list(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    let page = PageQuery::read(&uri, true)?;
    let (memberships, total) =
        directory::membership_page(&tx, directory::memberships(organisation), &page).await?;
    tx.commit().await?;
    let items = memberships
        .iter()
        .map(|(member, role, user)| {
            let role = role
                .as_ref()
                .ok_or_else(|| Problem::internal("resolve membership role"))?;
            Ok(responses::membership(
                member,
                role,
                user.as_ref(),
                access.allows("manage_memberships"),
            ))
        })
        .collect::<Result<_>>()?;
    Ok(Json(page.page(items, total)))
}

async fn create(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let read = repository::snapshot(&ctx.db).await?;
    directory::access(&read, organisation, actor.user_id)
        .await?
        .require("manage_memberships")?;
    read.commit().await?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    let email = fields.required("email", wire::email);
    let role = fields.required("roleId", wire::record_id);
    fields.finish()?;
    let email = email.expect("validated email");

    let tx = ctx.db.begin().await?;
    repository::lock_email(&tx, &email).await?;
    repository::lock_organisation(&tx, organisation).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    access.require("manage_memberships")?;
    let role = directory::role(&tx, organisation, role.expect("validated role")).await?;
    access.may_delegate(&directory::grants(&tx, organisation, role.id).await?)?;
    let user = repository::user_by_email(&tx, &email).await?;
    let invited = repository::invitations(&email)
        .filter(membership::Column::OrganisationId.eq(organisation))
        .one(&tx)
        .await?
        .is_some();
    let linked = match &user {
        Some(user) => directory::memberships(organisation)
            .filter(membership::Column::UserId.eq(user.id))
            .one(&tx)
            .await?
            .is_some(),
        None => false,
    };
    if invited || linked {
        return Err(Kind::DuplicateMembership.into());
    }

    let at = repository::command_time();
    let member = directory::insert_membership(
        &tx,
        &role,
        user.as_ref().map(|record| record.id),
        &email,
        at,
    )
    .await?;
    Activity {
        db: &tx,
        organisation_id: organisation,
        actor_id: access.membership.id,
        at,
    }
    .created(
        "membership",
        member.id,
        responses::membership_values(&member, user.as_ref()),
    )
    .await?;
    tx.commit().await?;
    Ok(responses::created(
        format!("/organisations/{organisation}/memberships/{}", member.id),
        responses::membership(&member, &role, user.as_ref(), true),
    ))
}

async fn update(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let organisation = super::organisation_id(request.uri())?;
    let (tx, _, access) = super::begin_write(&ctx.db, organisation, &actor).await?;
    let id = wire::path_id(request.uri(), 4, "membershipId")?;
    let (member, user) = directory::memberships(organisation)
        .filter(membership::Column::Id.eq(id))
        .find_also_related(user::Entity)
        .one(&tx)
        .await?
        .ok_or(Kind::NotFound)?;

    access.require("manage_memberships")?;
    let current_role = directory::role(&tx, organisation, member.role_id).await?;
    access.may_delegate(&directory::grants(&tx, organisation, member.role_id).await?)?;
    wire::no_query(request.uri())?;
    let mut fields = Fields::new(wire::json(request).await?)?;
    fields.require_change(&["roleId", "state"]);
    let role_id = fields.optional("roleId", wire::record_id);
    let state = fields.optional("state", |value| {
        wire::choice(value, &["active", "suspended"])
    });
    let version = fields.required("version", wire::version);
    fields.finish()?;
    let role = match role_id {
        Some(role_id) if role_id != current_role.id => {
            let role = directory::role(&tx, organisation, role_id).await?;
            access.may_delegate(&directory::grants(&tx, organisation, role.id).await?)?;
            role
        }
        _ => current_role.clone(),
    };
    let version = version.expect("validated version");
    repository::check_version(member.version, version)?;
    if member.state == "invited" && state.is_some() {
        return Err(Kind::LifecycleConflict.into());
    }

    let state = state.unwrap_or_else(|| member.state.clone());
    let state_changed = state != member.state;
    if member.state == "active"
        && current_role.is_administrator
        && (!role.is_administrator || state_changed)
    {
        let others = directory::memberships(organisation)
            .filter(membership::Column::RoleId.eq(current_role.id))
            .filter(membership::Column::State.eq("active"))
            .filter(membership::Column::Id.ne(member.id))
            .count(&tx)
            .await?;
        if others == 0 {
            return Err(Kind::LastAdministrator.into());
        }
    }
    if state_changed && state == "suspended" && has_unfinished_work(&tx, organisation, id).await? {
        return Err(Kind::LifecycleConflict.into());
    }
    if !state_changed && role.id == member.role_id {
        tx.commit().await?;
        return Ok(
            Json(responses::membership(&member, &role, user.as_ref(), true)).into_response(),
        );
    }

    let action = match (state_changed, state.as_str()) {
        (true, "suspended") => "suspended",
        (true, "active") => "resumed",
        _ => "updated",
    };
    let at = repository::command_time();
    let before = responses::membership_values(&member, user.as_ref());
    let mut edit: membership::ActiveModel = member.into();
    edit.role_id = Set(role.id);
    edit.state = Set(state);
    edit.version = Set(version + 1);
    edit.updated_at = Set(at);
    let record = membership::Entity::update(edit)
        .validate()?
        .filter(membership::Column::OrganisationId.eq(organisation))
        .exec(&tx)
        .await?;
    directory::mark_held(&tx, &role).await?;
    Activity {
        db: &tx,
        organisation_id: organisation,
        actor_id: access.membership.id,
        at,
    }
    .changed(
        "membership",
        id,
        action,
        before,
        responses::membership_values(&record, user.as_ref()),
    )
    .await?;

    // The mutation can revoke the caller's access to its own result or email.
    let response = if access.membership.id == record.id && record.state != "active" {
        StatusCode::NO_CONTENT.into_response()
    } else {
        let can_see_email = if access.membership.id == record.id {
            directory::access(&tx, organisation, actor.user_id)
                .await?
                .allows("manage_memberships")
        } else {
            access.allows("manage_memberships")
        };
        Json(responses::membership(
            &record,
            &role,
            user.as_ref(),
            can_see_email,
        ))
        .into_response()
    };
    tx.commit().await?;
    Ok(response)
}

async fn has_unfinished_work(
    db: &DatabaseTransaction,
    organisation: i64,
    member: i64,
) -> Result<bool> {
    let query = Statement::from_sql_and_values(
        db.get_database_backend(),
        "SELECT EXISTS (
            SELECT 1 FROM tasks
            WHERE organisation_id = $1 AND assignee_membership_id = $2
              AND state IN ('to_do', 'in_progress', 'blocked')
         ) OR EXISTS (
            SELECT 1 FROM work_orders
            WHERE organisation_id = $1 AND owner_membership_id = $2
              AND state NOT IN ('closed', 'cancelled')
         ) AS occupied",
        [organisation.into(), member.into()],
    );
    db.query_one_raw(query)
        .await?
        .ok_or_else(|| Problem::internal("check membership work"))?
        .try_get("", "occupied")
        .map_err(Problem::from)
}
