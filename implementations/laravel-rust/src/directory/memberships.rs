use std::collections::HashMap;

use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::http::Response;
use laravel::model::update;
use laravel::{Result, db};
use serde_json::json;

use crate::clock::command_time;
use crate::directory::{
    Changes, DirectoryPolicy, Member, get_page, grants_for, lock_email, lock_organisation,
    mark_role_held, membership_json, page_json, read_snapshot, record, reference, role_grants,
    scoped_role,
};
use crate::models::{Membership, Organisation, Role, User};
use crate::problem::{Problem, empty, json_response};
use crate::wire::{self, MembershipCreate, MembershipPatch, Page};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let uri = request.into_parts().0.uri;
    let organisation_id = wire::path_id(&uri, 2, "organisationId")?;
    db::transaction(async |_| {
        read_snapshot().await?;
        let actor = Member::active(&user, organisation_id).await?;
        let page = Page::read(&uri, true)?;
        let query = Membership::in_organisation(organisation_id).filter(
            page.state
                .as_deref()
                .map(|state| Membership::state.eq(state)),
        );
        let (memberships, total) = get_page(query, &page).await?;
        let roles = roles_for(&memberships).await?;
        let users: HashMap<_, _> = User::query()
            .filter(
                User::id.is_in(
                    memberships
                        .iter()
                        .filter_map(|membership| membership.user_id)
                        .collect::<Vec<_>>(),
                ),
            )
            .get()
            .await?
            .into_iter()
            .map(|user| (user.id, user))
            .collect();
        let show_email = actor.allows("manage_memberships");
        let items = memberships
            .iter()
            .map(|membership| {
                let role = roles
                    .get(&(organisation_id, membership.role_id))
                    .ok_or(Problem::Internal)?;
                let user = membership.user_id.and_then(|id| users.get(&id));
                Ok(membership_json(membership, role, user, show_email))
            })
            .collect::<Result<Vec<_>>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    })
    .await
}

pub async fn mine(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let page = Page::read(request.uri(), true)?;
    db::transaction(async |_| {
        read_snapshot().await?;
        let query = Membership::query()
            .filter(Membership::user_id.eq(user.id))
            .filter(
                page.state
                    .as_deref()
                    .map(|state| Membership::state.eq(state)),
            );
        let (memberships, total) = get_page(query, &page).await?;
        let roles = roles_for(&memberships).await?;
        let mut grants = grants_for(roles.keys().copied()).await?;
        let organisations: HashMap<_, _> = Organisation::query()
            .filter(
                Organisation::id.is_in(
                    memberships
                        .iter()
                        .map(|membership| membership.organisation_id)
                        .collect::<Vec<_>>(),
                ),
            )
            .get()
            .await?
            .into_iter()
            .map(|organisation| (organisation.id, organisation))
            .collect();
        let items = memberships
            .iter()
            .map(|membership| {
                let key = (membership.organisation_id, membership.role_id);
                let role = roles.get(&key).ok_or(Problem::Internal)?;
                let organisation = organisations
                    .get(&membership.organisation_id)
                    .ok_or(Problem::Internal)?;
                let mut value = membership_json(membership, role, Some(&user), false);
                value["organisation"] = reference(organisation.id, &organisation.name);
                value["permissions"] = json!(grants.remove(&key).unwrap_or_default());
                Ok(value)
            })
            .collect::<Result<Vec<_>>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    })
    .await
}

async fn roles_for(memberships: &[Membership]) -> Result<HashMap<(i64, i64), Role>> {
    let scope = db::any(memberships.iter().map(|membership| {
        Role::organisation_id.eq(membership.organisation_id) & Role::id.eq(membership.role_id)
    }));
    Ok(Role::query()
        .filter(scope)
        .get()
        .await?
        .into_iter()
        .map(|role| ((role.organisation_id, role.id), role))
        .collect())
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let organisation_id = wire::path_id(request.uri(), 2, "organisationId")?;
    Member::active(&user, organisation_id)
        .await?
        .authorize(DirectoryPolicy::manage_memberships, ())
        .await?;
    wire::no_query(request.uri())?;
    let input = MembershipCreate::read(request).await?;
    db::transaction(async |_| {
        lock_email(&input.email).await?;
        lock_organisation(organisation_id).await?;
        let actor = Member::active(&user, organisation_id).await?;
        actor.authorize(DirectoryPolicy::manage_memberships, ()).await?;
        let role = scoped_role(organisation_id, input.role_id).await?;
        actor.delegate(&role_grants(organisation_id, role.id).await?).await?;

        let linked = User::by_email(&input.email).await?;
        let user_id = linked.as_ref().map(|user| user.id);
        let duplicate_invitation = Membership::invitations(&input.email)
            .filter(Membership::organisation_id.eq(organisation_id)).exists().await?;
        let duplicate_link = match user_id {
            Some(user_id) => Membership::in_organisation(organisation_id)
                .filter(Membership::user_id.eq(user_id)).exists().await?,
            None => false,
        };
        Problem::DuplicateMembership.require(!duplicate_invitation && !duplicate_link)?;

        let now = command_time();
        let state = if linked.is_some() { "active" } else { "invited" };
        let invited_email = linked.is_none().then(|| input.email.clone());
        let membership = Membership::create().organisation_id(organisation_id).role_id(role.id)
            .user_id(user_id).invited_email(invited_email).state(state).created_at(now).updated_at(now).await?;
        mark_role_held(&role).await?;
        let values = json!({
            "userId": user_id.map(|id| id.to_string()), "name": linked.as_ref().map(|user| &user.name),
            "email": input.email, "roleId": role.id.to_string(), "state": state
        });
        record(&actor.membership, "created", "membership", membership.id, now, (None, Some(values))).await?;
        Ok(json_response(201, membership_json(&membership, &role, linked.as_ref(), true))
            .with_header("location", format!("/organisations/{organisation_id}/memberships/{}", membership.id)))
    }).await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let organisation_id = wire::path_id(request.uri(), 2, "organisationId")?;
    let actor = Member::active(&user, organisation_id).await?;
    let id = wire::path_id(request.uri(), 4, "membershipId")?;
    let target = Membership::in_organisation(organisation_id)
        .find(id)
        .await?
        .ok_or(Problem::NotFound)?;
    actor
        .authorize(DirectoryPolicy::manage_memberships, ())
        .await?;
    actor
        .delegate(&role_grants(organisation_id, target.role_id).await?)
        .await?;
    wire::no_query(request.uri())?;
    let input = MembershipPatch::read(request).await?;
    db::transaction(async |_| {
        lock_organisation(organisation_id).await?;
        let actor = Member::active(&user, organisation_id).await?;
        let mut target = Membership::in_organisation(organisation_id)
            .lock_for_update()
            .find(id)
            .await?
            .ok_or(Problem::NotFound)?;
        actor
            .authorize(DirectoryPolicy::manage_memberships, ())
            .await?;
        let current_role = scoped_role(organisation_id, target.role_id).await?;
        let current_grants = role_grants(organisation_id, current_role.id).await?;
        actor.delegate(&current_grants).await?;
        let new_role_id = input.role_id.unwrap_or(current_role.id);
        let (role, grants) = if new_role_id == current_role.id {
            (current_role.clone(), current_grants)
        } else {
            (
                scoped_role(organisation_id, new_role_id).await?,
                role_grants(organisation_id, new_role_id).await?,
            )
        };
        actor.delegate(&grants).await?;
        Problem::StaleVersion.require(target.version == input.version)?;

        let state = input.state.as_deref().unwrap_or(&target.state);
        Problem::Lifecycle.require(target.state != "invited" || input.state.is_none())?;
        if target.state == "active" && state == "suspended" {
            Problem::Lifecycle.require(!unfinished_work(&target).await?)?;
        }
        if target.state == "active"
            && current_role.is_administrator
            && (state != "active" || !role.is_administrator)
        {
            let another = Membership::in_organisation(organisation_id)
                .filter(
                    Membership::role_id.eq(current_role.id)
                        & Membership::state.eq("active")
                        & Membership::id.ne(id),
                )
                .exists()
                .await?;
            Problem::LastAdministrator.require(another)?;
        }

        let mut changes = Changes::default();
        changes.field("roleId", target.role_id.to_string(), role.id.to_string());
        changes.field("state", &target.state, state);
        if changes.changed() {
            let now = command_time();
            let action = match (target.state.as_str(), state) {
                ("active", "suspended") => "suspended",
                ("suspended", "active") => "resumed",
                _ => "updated",
            };
            mark_role_held(&role).await?;
            update!(target {
                role_id: role.id,
                state: state.to_owned(),
                version: target.version + 1,
                updated_at: now
            })
            .await?;
            record(
                &actor.membership,
                action,
                "membership",
                id,
                now,
                changes.values(),
            )
            .await?;
        }
        let show_email = if actor.membership.id == id {
            if target.state != "active" {
                return Ok(empty(204));
            }
            grants.iter().any(|grant| grant == "manage_memberships")
        } else {
            actor.allows("manage_memberships")
        };
        let linked = match target.user_id {
            Some(user_id) => User::find(user_id).await?,
            None => None,
        };
        Ok(json_response(
            200,
            membership_json(&target, &role, linked.as_ref(), show_email),
        ))
    })
    .await
}

async fn unfinished_work(membership: &Membership) -> Result<bool> {
    let organisation = membership.organisation_id;
    let member = membership.id;
    db::query!(
        "SELECT EXISTS (SELECT FROM tasks WHERE organisation_id = {organisation}
             AND assignee_membership_id = {member} AND state IN ('to_do', 'in_progress', 'blocked'))
         OR EXISTS (SELECT FROM work_orders WHERE organisation_id = {organisation}
             AND owner_membership_id = {member} AND state NOT IN ('closed', 'cancelled'))"
    )
    .scalar::<bool>()
    .await?
    .ok_or_else(|| Problem::Internal.into())
}
