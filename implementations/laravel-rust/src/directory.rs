pub mod memberships;
pub mod organisations;
pub mod roles;

use std::collections::HashMap;

use laravel::Result;
use laravel::auth::{Authorizable, policy};
use laravel::db::{self, Builder, col};
use laravel::model::Model;
use laravel::time::Timestamp;
use serde_json::{Map, Value, json};

use crate::clock::instant;
use crate::models::{Membership, Organisation, Role, User};
use crate::problem::Problem;
use crate::wire::Page;

pub const PERMISSIONS: [&str; 14] = [
    "update_organisation",
    "manage_memberships",
    "manage_roles",
    "manage_customers",
    "manage_projects",
    "see_all_work",
    "manage_work_orders",
    "approve_work_orders",
    "sign_off_work_orders",
    "own_work_orders",
    "be_assigned_tasks",
    "contribute",
    "see_activity_log",
    "see_reports",
];

type RoleKey = (i64, i64);
type Grants = HashMap<RoleKey, Vec<String>>;

pub struct Member {
    pub membership: Membership,
    pub permissions: Vec<String>,
}

impl Authorizable for Member {}

impl Member {
    pub fn allows(&self, permission: &str) -> bool {
        self.permissions.iter().any(|granted| granted == permission)
    }

    pub async fn active(user: &User, organisation_id: i64) -> Result<Self> {
        let membership = Self::active_membership(user, organisation_id).await?;
        let permissions = role_grants(organisation_id, membership.role_id).await?;
        Ok(Self {
            membership,
            permissions,
        })
    }

    pub async fn active_membership(user: &User, organisation_id: i64) -> Result<Membership> {
        Membership::in_organisation(organisation_id)
            .filter(Membership::user_id.eq(user.id) & Membership::state.eq("active"))
            .first()
            .await?
            .ok_or_else(|| Problem::NotFound.into())
    }

    pub async fn delegate(&self, grants: &[String]) -> Result<()> {
        self.authorize(DirectoryPolicy::delegate, grants).await
    }
}

pub struct DirectoryPolicy;

#[policy]
impl DirectoryPolicy {
    pub fn update_organisation(member: &Member) -> bool {
        member.allows("update_organisation")
    }

    pub fn manage_memberships(member: &Member) -> bool {
        member.allows("manage_memberships")
    }

    pub fn manage_roles(member: &Member) -> bool {
        member.allows("manage_roles")
    }

    pub fn delegate(member: &Member, grants: &[String]) -> bool {
        grants.iter().all(|grant| member.allows(grant))
    }
}

pub async fn lock_organisation(id: i64) -> Result<Organisation> {
    Organisation::query()
        .lock_for_update()
        .find(id)
        .await?
        .ok_or_else(|| Problem::NotFound.into())
}

pub async fn lock_email(email: &str) -> Result<()> {
    db::query!("SELECT pg_advisory_xact_lock(hashtextextended({email}, 0))")
        .select()
        .await?;
    Ok(())
}

pub async fn read_snapshot() -> Result<()> {
    db::query!("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .statement()
        .await?;
    Ok(())
}

pub async fn get_page<M: Model>(query: Builder<M>, page: &Page) -> Result<(Vec<M>, u64)> {
    let total = query.count().await?;
    let items = query
        .order_by(col("created_at").desc())
        .order_by(db::raw!("id::text COLLATE \"C\"").asc())
        .offset(page.offset)
        .limit(page.limit)
        .get()
        .await?;
    Ok((items, total))
}

pub fn page_json(items: Vec<Value>, page: Page, total: u64) -> Value {
    json!({ "items": items, "offset": page.offset, "limit": page.limit, "total": total })
}

pub async fn scoped_role(organisation_id: i64, role_id: i64) -> Result<Role> {
    Role::in_organisation(organisation_id)
        .find(role_id)
        .await?
        .ok_or_else(|| Problem::NotFound.into())
}

pub async fn role_grants(organisation_id: i64, role_id: i64) -> Result<Vec<String>> {
    let key = (organisation_id, role_id);
    Ok(grants_for([key]).await?.remove(&key).unwrap_or_default())
}

pub async fn grants_for(keys: impl IntoIterator<Item = RoleKey>) -> Result<Grants> {
    let filters = db::any(keys.into_iter().map(|(organisation_id, role_id)| {
        col("rp.organisation_id").eq(organisation_id) & col("rp.role_id").eq(role_id)
    }));
    #[derive(db::FromRow)]
    struct Grant {
        organisation_id: i64,
        role_id: i64,
        name: String,
    }

    let entries: Vec<Grant> = db::table("role_permissions as rp")
        .join("permissions as p", col("p.id").eq(col("rp.permission_id")))
        .filter(filters)
        .select(["rp.organisation_id", "rp.role_id", "p.name"])
        .order_by(col("p.id").asc())
        .get()
        .await?;
    let mut grants = Grants::new();
    for row in entries {
        grants
            .entry((row.organisation_id, row.role_id))
            .or_default()
            .push(row.name);
    }
    Ok(grants)
}

pub async fn replace_grants(
    role: &Role,
    current: &[String],
    proposed: &[String],
    now: Timestamp,
) -> Result<()> {
    let revoked: Vec<_> = current
        .iter()
        .filter(|name| !proposed.contains(name))
        .collect();
    let granted: Vec<_> = proposed
        .iter()
        .filter(|name| !current.contains(name))
        .collect();
    let organisation_id = role.organisation_id;
    let role_id = role.id;
    if !revoked.is_empty() {
        db::query!(
            "DELETE FROM role_permissions WHERE organisation_id = {organisation_id} AND role_id = {role_id}
             AND permission_id IN (SELECT id FROM permissions WHERE name IN ({...revoked}))"
        ).delete().await?;
    }
    if !granted.is_empty() {
        db::query!(
            "INSERT INTO role_permissions (organisation_id, role_id, permission_id, created_at, updated_at)
             SELECT {organisation_id}, {role_id}, id, {now}, {now} FROM permissions WHERE name IN ({...granted})"
        ).insert().await?;
    }
    Ok(())
}

pub async fn mark_role_held(role: &Role) -> Result<()> {
    if !role.ever_held {
        let id = role.id;
        let organisation_id = role.organisation_id;
        // This private marker is not an edit of the role's public representation.
        db::query!("UPDATE roles SET ever_held = true WHERE organisation_id = {organisation_id} AND id = {id}")
            .update().await?;
    }
    Ok(())
}

pub fn reference(id: i64, name: &str) -> Value {
    json!({ "id": id.to_string(), "name": name })
}

pub fn user_json(user: &User) -> Value {
    json!({
        "id": user.id.to_string(), "name": user.name, "email": user.email,
        "createdAt": instant(user.created_at), "updatedAt": instant(user.updated_at)
    })
}

pub fn role_json(role: &Role, permissions: &[String]) -> Value {
    json!({
        "id": role.id.to_string(), "name": role.name, "permissions": permissions, "version": role.version,
        "createdAt": instant(role.created_at), "updatedAt": instant(role.updated_at)
    })
}

pub fn membership_json(
    membership: &Membership,
    role: &Role,
    user: Option<&User>,
    show_email: bool,
) -> Value {
    let mut value = json!({
        "id": membership.id.to_string(), "version": membership.version, "state": membership.state,
        "userId": membership.user_id.map(|id| id.to_string()), "name": user.map(|user| &user.name),
        "role": reference(role.id, &role.name),
        "createdAt": instant(membership.created_at), "updatedAt": instant(membership.updated_at)
    });
    if show_email {
        value["email"] = json!(
            user.map(|user| &user.email)
                .or(membership.invited_email.as_ref())
        );
    }
    value
}

#[derive(Default)]
pub struct Changes {
    pub before: Map<String, Value>,
    pub after: Map<String, Value>,
}

impl Changes {
    pub fn field(
        &mut self,
        name: &str,
        before: impl serde::Serialize,
        after: impl serde::Serialize,
    ) {
        let before = json!(before);
        let after = json!(after);
        if before != after {
            self.before.insert(name.to_owned(), before);
            self.after.insert(name.to_owned(), after);
        }
    }

    pub fn changed(&self) -> bool {
        !self.after.is_empty()
    }

    pub fn values(self) -> (Option<Value>, Option<Value>) {
        (
            Some(Value::Object(self.before)),
            Some(Value::Object(self.after)),
        )
    }
}

pub async fn record(
    actor: &Membership,
    action: &str,
    record_type: &str,
    record_id: i64,
    now: Timestamp,
    (before, after): (Option<Value>, Option<Value>),
) -> Result<()> {
    record_with_ancestry(
        actor,
        action,
        (record_type, record_id),
        now,
        (before, after),
        None,
    )
    .await
}

pub struct Ancestry {
    pub parent_type: &'static str,
    pub parent_id: i64,
    pub work_order_id: Option<i64>,
}

pub async fn record_with_ancestry(
    actor: &Membership,
    action: &str,
    (record_type, record_id): (&str, i64),
    now: Timestamp,
    (before, after): (Option<Value>, Option<Value>),
    ancestry: Option<Ancestry>,
) -> Result<()> {
    let parent_type = ancestry.as_ref().map(|link| link.parent_type);
    let parent_id = ancestry.as_ref().map(|link| link.parent_id);
    let work_order_id = ancestry.as_ref().and_then(|link| link.work_order_id);
    let organisation_id = actor.organisation_id;
    let actor_id = actor.id;
    let before = before.map(|values| values.to_string());
    let after = after.map(|values| values.to_string());
    db::query!(
        "INSERT INTO activity_records
         (organisation_id, actor_membership_id, action, record_type, record_id,
          parent_type, parent_id, work_order_id, occurred_at, before_values, after_values, created_at, updated_at)
         VALUES ({organisation_id}, {actor_id}, {action}, {record_type}, {record_id},
                 {parent_type}, {parent_id}, {work_order_id}, {now}, CAST({before} AS text)::jsonb, CAST({after} AS text)::jsonb, {now}, {now})"
    )
    .insert()
    .await?;
    Ok(())
}
