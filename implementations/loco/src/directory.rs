use std::collections::BTreeMap;

use sea_orm::{
    ActiveModelTrait, ColumnTrait, Condition, ConnectionTrait, DatabaseTransaction, EntityTrait,
    PaginatorTrait, QueryFilter, QueryOrder, QuerySelect, Set, sea_query::Expr,
};

use crate::{
    models::{membership, permission, role, role_permission},
    problem::{Kind, Problem, Result},
    repository::Instant,
    wire::PageQuery,
};

pub struct MembershipAccess {
    pub membership: membership::Model,
    permissions: Vec<String>,
}

impl MembershipAccess {
    pub fn allows(&self, name: &str) -> bool {
        self.permissions.iter().any(|grant| grant == name)
    }

    pub fn require(&self, name: &str) -> Result<()> {
        if self.allows(name) {
            Ok(())
        } else {
            Err(Kind::Forbidden.into())
        }
    }

    pub fn may_delegate(&self, permissions: &[String]) -> Result<()> {
        if permissions.iter().all(|name| self.allows(name)) {
            Ok(())
        } else {
            Err(Kind::Forbidden.into())
        }
    }
}

pub fn memberships(organisation: i64) -> sea_orm::Select<membership::Entity> {
    membership::Entity::find().filter(membership::Column::OrganisationId.eq(organisation))
}

pub async fn active(
    db: &impl ConnectionTrait,
    organisation: i64,
    user_id: i64,
) -> Result<Option<membership::Model>> {
    Ok(memberships(organisation)
        .filter(membership::Column::UserId.eq(user_id))
        .filter(membership::Column::State.eq("active"))
        .one(db)
        .await?)
}

pub async fn access(
    db: &impl ConnectionTrait,
    organisation: i64,
    user_id: i64,
) -> Result<MembershipAccess> {
    let membership = active(db, organisation, user_id)
        .await?
        .ok_or(Kind::NotFound)?;
    membership_access(db, membership).await
}

pub async fn access_for_membership(
    db: &impl ConnectionTrait,
    organisation: i64,
    id: i64,
) -> Result<Option<MembershipAccess>> {
    let record = memberships(organisation)
        .filter(membership::Column::Id.eq(id))
        .filter(membership::Column::State.eq("active"))
        .one(db)
        .await?;
    match record {
        Some(record) => Ok(Some(membership_access(db, record).await?)),
        None => Ok(None),
    }
}

async fn membership_access(
    db: &impl ConnectionTrait,
    membership: membership::Model,
) -> Result<MembershipAccess> {
    let permissions = grants(db, membership.organisation_id, membership.role_id).await?;
    Ok(MembershipAccess {
        membership,
        permissions,
    })
}

pub async fn role(db: &impl ConnectionTrait, organisation: i64, id: i64) -> Result<role::Model> {
    role::Entity::find_by_id(id)
        .filter(role::Column::OrganisationId.eq(organisation))
        .one(db)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn grants_for_roles(
    db: &impl ConnectionTrait,
    roles: impl IntoIterator<Item = (i64, i64)>,
) -> Result<BTreeMap<(i64, i64), Vec<String>>> {
    let mut grants: BTreeMap<_, Vec<_>> =
        roles.into_iter().map(|pair| (pair, Vec::new())).collect();
    if grants.is_empty() {
        return Ok(grants);
    }
    let mut scope = Condition::any();
    for &(organisation, role) in grants.keys() {
        scope = scope.add(
            Condition::all()
                .add(role_permission::Column::OrganisationId.eq(organisation))
                .add(role_permission::Column::RoleId.eq(role)),
        );
    }
    let rows = role_permission::Entity::find()
        .filter(scope)
        .find_also_related(permission::Entity)
        .order_by_asc(permission::Column::Id)
        .all(db)
        .await?;
    for (edge, permission) in rows {
        let permission = permission.ok_or_else(|| Problem::internal("resolve role grant"))?;
        grants
            .get_mut(&(edge.organisation_id, edge.role_id))
            .expect("scoped role grant")
            .push(permission.name);
    }
    Ok(grants)
}

pub async fn grants(
    db: &impl ConnectionTrait,
    organisation: i64,
    role: i64,
) -> Result<Vec<String>> {
    Ok(grants_for_roles(db, [(organisation, role)])
        .await?
        .remove(&(organisation, role))
        .unwrap_or_default())
}

pub async fn insert_role(
    db: &DatabaseTransaction,
    organisation: i64,
    name: String,
    administrator: bool,
    permissions: &[String],
    at: Instant,
) -> Result<role::Model> {
    let role = role::ActiveModel {
        organisation_id: Set(organisation),
        name: Set(name),
        is_administrator: Set(administrator),
        ever_held: Set(false),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(db)
    .await
    .map_err(role_name_conflict)?;
    replace_grants(db, &role, &[], permissions, at).await?;
    Ok(role)
}

pub fn role_name_conflict(error: sea_orm::DbErr) -> Problem {
    Problem::unique_violation(error, "roles_organisation_name_key", Kind::DuplicateName)
}

pub async fn replace_grants(
    db: &DatabaseTransaction,
    role: &role::Model,
    current: &[String],
    proposed: &[String],
    at: Instant,
) -> Result<()> {
    let added = proposed
        .iter()
        .filter(|name| !current.contains(name))
        .collect::<Vec<_>>();
    let removed = current
        .iter()
        .filter(|name| !proposed.contains(name))
        .collect::<Vec<_>>();
    if added.is_empty() && removed.is_empty() {
        return Ok(());
    }
    let catalogue = permission::Entity::find()
        .filter(
            permission::Column::Name.is_in(added.iter().chain(&removed).map(|name| name.as_str())),
        )
        .all(db)
        .await?;
    if catalogue.len() != added.len() + removed.len() {
        return Err(Problem::internal("resolve permission catalogue"));
    }
    if !removed.is_empty() {
        role_permission::Entity::delete_many()
            .filter(role_permission::Column::OrganisationId.eq(role.organisation_id))
            .filter(role_permission::Column::RoleId.eq(role.id))
            .filter(
                role_permission::Column::PermissionId.is_in(
                    catalogue
                        .iter()
                        .filter(|item| removed.contains(&&item.name))
                        .map(|item| item.id),
                ),
            )
            .exec(db)
            .await?;
    }
    if !added.is_empty() {
        role_permission::Entity::insert_many(
            catalogue
                .into_iter()
                .filter(|item| added.contains(&&item.name))
                .map(|item| role_permission::ActiveModel {
                    organisation_id: Set(role.organisation_id),
                    role_id: Set(role.id),
                    permission_id: Set(item.id),
                    created_at: Set(at),
                    updated_at: Set(at),
                    ..Default::default()
                }),
        )
        .exec(db)
        .await?;
    }
    Ok(())
}

pub async fn mark_held(db: &DatabaseTransaction, role: &role::Model) -> Result<()> {
    if !role.ever_held {
        role::Entity::update_many()
            .col_expr(role::Column::EverHeld, Expr::value(true))
            .filter(role::Column::OrganisationId.eq(role.organisation_id))
            .filter(role::Column::Id.eq(role.id))
            .exec(db)
            .await?;
    }
    Ok(())
}

pub async fn insert_membership(
    db: &DatabaseTransaction,
    role: &role::Model,
    user_id: Option<i64>,
    email: &str,
    at: Instant,
) -> Result<membership::Model> {
    let member = membership::ActiveModel {
        organisation_id: Set(role.organisation_id),
        user_id: Set(user_id),
        invited_email: Set(user_id.is_none().then(|| email.to_owned())),
        role_id: Set(role.id),
        state: Set(if user_id.is_some() {
            "active"
        } else {
            "invited"
        }
        .into()),
        version: Set(1),
        created_at: Set(at),
        updated_at: Set(at),
        ..Default::default()
    }
    .insert(db)
    .await?;
    mark_held(db, role).await?;
    Ok(member)
}

pub fn by_state(
    query: sea_orm::Select<membership::Entity>,
    page: &PageQuery,
) -> sea_orm::Select<membership::Entity> {
    match &page.state {
        Some(state) => query.filter(membership::Column::State.eq(state)),
        None => query,
    }
}

pub async fn membership_page(
    db: &DatabaseTransaction,
    query: sea_orm::Select<membership::Entity>,
    page: &PageQuery,
) -> Result<(
    Vec<(
        membership::Model,
        Option<role::Model>,
        Option<crate::models::user::Model>,
    )>,
    i64,
)> {
    use crate::models::user;
    let query = by_state(query, page);
    let total = query.clone().count(db).await? as i64;
    let items = query
        .find_also_related(role::Entity)
        .find_also_related(user::Entity)
        .order_by_desc(membership::Column::CreatedAt)
        .order_by_asc(Expr::cust(r#"memberships.id::text COLLATE "C""#))
        .offset(page.offset as u64)
        .limit(page.limit as u64)
        .all(db)
        .await?;
    Ok((items, total))
}
