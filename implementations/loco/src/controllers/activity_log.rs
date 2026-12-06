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

fn visibility(access: &MembershipAccess) -> Condition {
    use activity_record::Column::*;
    let mut visible = Condition::any().add(RecordType.is_in(["organisation", "membership", "role"]));
    if access.allows("see_all_work") {
        visible = visible.add(RecordType.is_in([
            "customer", "project", "work_order", "task", "comment", "attachment",
        ]));
    } else {
        visible = visible
            .add(
                Condition::all().add(RecordType.eq("customer")).add(
                    RecordId.in_subquery(
                        work::visible_customers(access)
                            .select_only()
                            .column(customer::Column::Id)
                            .into_query(),
                    ),
                ),
            )
            .add(
                Condition::all()
                    .add(RecordType.eq("project"))
                    .add(RecordId.in_subquery(project_ids(access))),
            )
            .add(
                Condition::all()
                    .add(RecordType.eq("attachment"))
                    .add(ParentType.eq("project"))
                    .add(ParentId.in_subquery(project_ids(access))),
            )
            .add(
                Condition::all()
                    .add(RecordType.eq("work_order"))
                    .add(RecordId.in_subquery(order_ids(access))),
            )
            .add(
                Condition::all()
                    .add(RecordType.is_in(["task", "comment", "attachment"]))
                    .add(WorkOrderId.in_subquery(order_ids(access))),
            );
    }
    if access.allows("see_reports") {
        visible = visible.add(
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
    visible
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
    let mut query = activity_record::Entity::find()
        .filter(OrganisationId.eq(organisation))
        .filter(visibility(&access));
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
    let (query, total) = work::count_page(&tx, query, &page).await?;
    let rows = query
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
