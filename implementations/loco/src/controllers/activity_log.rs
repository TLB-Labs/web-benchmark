use axum::{Json, extract::State, http::Uri, routing::get};
use loco_rs::{app::AppContext, controller::Routes};
use sea_orm::{
    ColumnTrait, Condition, EntityTrait, QueryFilter, QueryOrder, QuerySelect, QueryTrait,
    sea_query::Expr,
};
use serde_json::{Value, json};

use crate::{
    auth::SignedIn,
    directory::{self, MembershipAccess},
    models::{activity_record, customer, project, report, work_order},
    problem::{FieldError, Kind, Problem, Result},
    repository, responses,
    wire::{self, Page, PageQuery},
    work::{self, views},
};

const RECORD_TYPES: &[&str] = &[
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

pub fn routes() -> Routes {
    Routes::new().add("/organisations/{organisationId}/activity-log", get(index))
}

fn activity_visibility(access: &MembershipAccess) -> Vec<Condition> {
    use activity_record::Column::*;
    let mut branches = if access.allows("see_all_work") {
        vec![Condition::all().add(Expr::cust(
            "record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')",
        ))]
    } else {
        let projects = project_ids(access);
        let orders = order_ids(access);
        vec![
            Condition::all().add(RecordType.is_in(["organisation", "membership", "role"])),
            Condition::all().add(RecordType.eq("customer")).add(
                RecordId.in_subquery(
                    work::visible_customers(access)
                        .select_only()
                        .column(customer::Column::Id)
                        .into_query(),
                ),
            ),
            Condition::all()
                .add(RecordType.eq("project"))
                .add(RecordId.in_subquery(projects.clone())),
            Condition::all()
                .add(RecordType.eq("work_order"))
                .add(RecordId.in_subquery(orders.clone())),
            Condition::all()
                .add(Expr::cust("record_type = 'attachment' AND parent_type = 'project'"))
                .add(ParentId.in_subquery(projects)),
            Condition::all()
                .add(Expr::cust("record_type IN ('task', 'comment', 'attachment')"))
                .add(WorkOrderId.is_not_null())
                .add(Expr::cust("parent_type IS DISTINCT FROM 'project'"))
                .add(WorkOrderId.in_subquery(orders)),
        ]
    };
    if access.allows("see_reports") {
        branches.push(
            Condition::all().add(RecordType.eq("report")).add(
                RecordId.in_subquery(
                    report::Entity::find()
                        .filter(
                            report::Column::OrganisationId.eq(access.membership.organisation_id),
                        )
                        .filter(report::Column::RequesterMembershipId.eq(access.membership.id))
                        .select_only()
                        .column(report::Column::Id)
                        .into_query(),
                ),
            ),
        );
    }
    branches
}

fn project_ids(access: &MembershipAccess) -> sea_orm::sea_query::SelectStatement {
    work::visible_projects(access)
        .select_only()
        .column(project::Column::Id)
        .into_query()
}

fn order_ids(access: &MembershipAccess) -> sea_orm::sea_query::SelectStatement {
    work::visible_orders(access)
        .select_only()
        .column(work_order::Column::Id)
        .into_query()
}

async fn index(
    State(ctx): State<AppContext>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Value>>> {
    use activity_record::Column::*;
    let organisation = super::organisation_id(&uri)?;
    let tx = repository::snapshot(&ctx.db).await?;
    let access = directory::access(&tx, organisation, actor.user_id).await?;
    access.require("see_activity_log")?;
    let (page, filters) = PageQuery::with_filters(
        &uri,
        &[
            ("recordType", |value| {
                wire::choice(json!(value), RECORD_TYPES).map(|_| ())
            }),
            ("recordId", |value| {
                wire::record_id(json!(value)).map(|_| ())
            }),
        ],
    )?;
    let mut query = activity_record::Entity::find().filter(OrganisationId.eq(organisation));
    if let Some(kind) = filters.get("recordType") {
        query = query.filter(RecordType.eq(kind));
    }
    if let Some(id) = filters.get("recordId") {
        if !filters.contains_key("recordType") {
            return Err(Problem::fields(
                Kind::InvalidParameters,
                vec![FieldError::new("query", "recordId", "invalid_combination")],
            ));
        }
        query = query.filter(RecordId.eq(id.parse::<i64>().expect("validated record ID")));
    }
    let mut visible = Condition::any();
    let mut total = 0;
    for branch in activity_visibility(&access) {
        total += query.clone().filter(branch.clone()).select_only()
            .expr_as(Expr::cust("COUNT(*)"), "total")
            .into_tuple::<i64>().one(&tx).await?
            .ok_or_else(|| Problem::internal("read activity total"))?;
        visible = visible.add(branch);
    }
    let rows = query.filter(visible).offset(page.offset as u64).limit(page.limit as u64)
        .order_by_desc(OccurredAt)
        .order_by_asc(Expr::cust(r#"activity_records.id::text COLLATE "C""#))
        .all(&tx)
        .await?;
    let people = views::membership_references(
        &tx,
        organisation,
        rows.iter().map(|row| row.actor_membership_id),
    )
    .await?;
    let items = rows
        .into_iter()
        .map(|mut row| {
            if row.record_type == "membership" && !access.allows("manage_memberships") {
                for values in [&mut row.before_values, &mut row.after_values]
                    .into_iter()
                    .flatten()
                {
                    if let Some(fields) = values.as_object_mut() {
                        fields.remove("email");
                    }
                }
            }
            Ok(responses::record(
                row.id,
                row.created_at,
                row.updated_at,
                json!({
                    "actor": views::membership_reference(&people, row.actor_membership_id)?,
                    "action": row.action,
                    "record": {"type": row.record_type, "id": row.record_id.to_string()},
                    "occurredAt": responses::instant(row.occurred_at), "before": row.before_values,
                    "after": row.after_values,
                }),
            ))
        })
        .collect::<Result<Vec<_>>>()?;
    tx.commit().await?;
    Ok(Json(page.page(items, total)))
}
