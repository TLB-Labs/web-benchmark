use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::http::Response;
use laravel::model::update;
use laravel::{Result, db};
use serde_json::json;

use crate::clock::command_time;
use crate::directory::{
    Changes, DirectoryPolicy, Member, get_page, grants_for, lock_organisation, page_json,
    read_snapshot, record, replace_grants, role_grants, role_json, scoped_role,
};
use crate::models::{Membership, Role, User};
use crate::problem::{Problem, empty, json_response};
use crate::wire::{self, Page, RoleCreate, RolePatch};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let uri = request.into_parts().0.uri;
    let organisation = wire::path_id(&uri, 2, "organisationId")?;
    db::transaction(async |_| {
        read_snapshot().await?;
        Member::active(&user, organisation).await?;
        let page = Page::read(&uri, false)?;
        let (roles, total) = get_page(Role::in_organisation(organisation), &page).await?;
        let mut grants = grants_for(roles.iter().map(|role| (organisation, role.id))).await?;
        let items = roles
            .iter()
            .map(|role| {
                role_json(
                    role,
                    &grants.remove(&(organisation, role.id)).unwrap_or_default(),
                )
            })
            .collect();
        Ok(json_response(200, page_json(items, page, total)))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    Member::active(&user, organisation)
        .await?
        .authorize(DirectoryPolicy::manage_roles, ())
        .await?;
    wire::no_query(request.uri())?;
    let input = RoleCreate::read(request).await?;
    db::transaction(async |_| {
        lock_organisation(organisation).await?;
        let actor = Member::active(&user, organisation).await?;
        actor.authorize(DirectoryPolicy::manage_roles, ()).await?;
        actor.delegate(&input.permissions).await?;
        unique_name(organisation, &input.name, None).await?;

        let now = command_time();
        let role = Role::create()
            .organisation_id(organisation)
            .name(input.name)
            .created_at(now)
            .updated_at(now)
            .await?;
        replace_grants(&role, &[], &input.permissions, now).await?;
        let values = json!({ "name": role.name, "permissions": input.permissions });
        record(
            &actor.membership,
            "created",
            "role",
            role.id,
            now,
            (None, Some(values)),
        )
        .await?;
        Ok(
            json_response(201, role_json(&role, &input.permissions)).with_header(
                "location",
                format!("/organisations/{organisation}/roles/{}", role.id),
            ),
        )
    })
    .await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    let actor = Member::active(&user, organisation).await?;
    let id = wire::path_id(request.uri(), 4, "roleId")?;
    scoped_role(organisation, id).await?;
    actor.authorize(DirectoryPolicy::manage_roles, ()).await?;
    actor
        .delegate(&role_grants(organisation, id).await?)
        .await?;
    wire::no_query(request.uri())?;
    let input = RolePatch::read(request).await?;
    db::transaction(async |_| {
        lock_organisation(organisation).await?;
        let actor = Member::active(&user, organisation).await?;
        let mut role = scoped_role(organisation, id).await?;
        actor.authorize(DirectoryPolicy::manage_roles, ()).await?;
        let current = role_grants(organisation, id).await?;
        actor.delegate(&current).await?;
        let proposed = input.permissions.as_deref().unwrap_or(&current);
        actor.delegate(proposed).await?;
        Problem::StaleVersion.require(role.version == input.version)?;
        Problem::Lifecycle.require(!role.is_administrator)?;

        let name = input.name.as_deref().unwrap_or(&role.name);
        let mut changes = Changes::default();
        changes.field("name", &role.name, name);
        changes.field("permissions", &current, proposed);
        if changes.changed() {
            let now = command_time();
            if role.name != name {
                unique_name(organisation, name, Some(id)).await?;
            }
            replace_grants(&role, &current, proposed, now).await?;
            update!(role {
                name: name.to_owned(),
                version: role.version + 1,
                updated_at: now
            })
            .await?;
            record(
                &actor.membership,
                "updated",
                "role",
                id,
                now,
                changes.values(),
            )
            .await?;
        }
        Ok(json_response(200, role_json(&role, proposed)))
    })
    .await
}

pub async fn delete(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let organisation = wire::path_id(request.uri(), 2, "organisationId")?;
    let actor = Member::active(&user, organisation).await?;
    let id = wire::path_id(request.uri(), 4, "roleId")?;
    scoped_role(organisation, id).await?;
    actor.authorize(DirectoryPolicy::manage_roles, ()).await?;
    actor
        .delegate(&role_grants(organisation, id).await?)
        .await?;
    let version = wire::deletion_version(request.uri())?;
    db::transaction(async |_| {
        lock_organisation(organisation).await?;
        let actor = Member::active(&user, organisation).await?;
        let role = scoped_role(organisation, id).await?;
        let grants = role_grants(organisation, id).await?;
        actor.authorize(DirectoryPolicy::manage_roles, ()).await?;
        actor.delegate(&grants).await?;
        Problem::StaleVersion.require(role.version == version)?;
        Problem::Lifecycle.require(!role.is_administrator && !role.ever_held)?;
        Problem::Lifecycle.require(
            !Membership::in_organisation(organisation)
                .filter(Membership::role_id.eq(id))
                .exists()
                .await?,
        )?;

        let values = json!({ "name": role.name, "permissions": grants });
        record(
            &actor.membership,
            "deleted",
            "role",
            id,
            command_time(),
            (Some(values), None),
        )
        .await?;
        Role::in_organisation(organisation)
            .filter(Role::id.eq(id))
            .delete()
            .await?;
        Ok(empty(204))
    })
    .await
}

async fn unique_name(organisation: i64, name: &str, except: Option<i64>) -> Result<()> {
    let name = name.to_ascii_lowercase();
    let mut query = Role::in_organisation(organisation)
        .filter(db::raw!("lower(btrim(name) COLLATE \"C\") = {name}"));
    if let Some(id) = except {
        query = query.filter(Role::id.ne(id));
    }
    Problem::DuplicateName.require(!query.exists().await?)
}
