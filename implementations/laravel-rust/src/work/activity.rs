use laravel::Result;
use laravel::auth::{Authenticated, Authorizable, policy};
use laravel::axum::extract::Request;
use laravel::db::{self, col};
use laravel::http::Response;
use laravel::time::Timestamp;
use serde_json::{Value, json};

use crate::clock::instant;
use crate::directory::{Member, page_json, reference};
use crate::models::User;
use crate::problem::{Problem, json_response};
use crate::wire::{Page, contributions::ACTIVITY_TYPES, positive_id};

use super::models::{Customer, Project, WorkOrder};
use super::reports::Report;
use super::{read, reads::member_names, visible_customers, visible_orders, visible_projects};

struct ActivityPolicy;

#[policy]
impl ActivityPolicy {
    fn view(actor: &Member) -> bool {
        actor.allows("see_activity_log")
    }
}

#[derive(db::FromRow)]
struct ActivityRecord {
    id: i64,
    actor_membership_id: i64,
    action: String,
    record_type: String,
    record_id: i64,
    occurred_at: Timestamp,
    before_values: Option<db::Json<Value>>,
    after_values: Option<db::Json<Value>>,
    created_at: Timestamp,
    updated_at: Timestamp,
}

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        actor.authorize(ActivityPolicy::view, ()).await?;
        let (page, filters) = Page::with_filters(request.uri(), |name, value| match name {
            "recordType" if ACTIVITY_TYPES.contains(&value) => Ok(()),
            "recordType" => Err("invalid_value"),
            "recordId" if positive_id(value).is_some() => Ok(()),
            "recordId" => Err("invalid_format"),
            _ => Err("unknown_field"),
        })?;
        let organisation = actor.membership.organisation_id;
        let kind = col("record_type");
        let id = col("record_id");
        let mut query = db::table("activity_records").filter(col("organisation_id").eq(organisation));
        if let Some(value) = filters.get("recordType") {
            query = query.filter(kind.clone().eq(value));
        }
        if let Some(record) = filters.get("recordId") {
            if !filters.contains_key("recordType") {
                return Err(Problem::Parameters.field("query", "recordId", "invalid_combination"));
            }
            query = query.filter(id.clone().eq(positive_id(record).unwrap()));
        }
        let mut branches: Vec<db::Condition> = if actor.allows("see_all_work") {
            vec![db::raw!("record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')").into()]
        } else {
            let customers = visible_customers(&actor).select_column(Customer::id);
            let projects = visible_projects(&actor).select_column(Project::id);
            let orders = visible_orders(&actor).select_column(WorkOrder::id);
            vec![
                kind.clone().is_in(["organisation", "membership", "role"]),
                kind.clone().eq("customer") & id.clone().is_in(customers),
                kind.clone().eq("project") & id.clone().is_in(projects.clone()),
                kind.clone().eq("work_order") & id.clone().is_in(orders.clone()),
                db::Condition::from(db::raw!("record_type = 'attachment' AND parent_type = 'project'"))
                    & col("parent_id").is_in(projects),
                // The retained order ID is available after a task or contribution is deleted.
                db::Condition::from(db::raw!("record_type IN ('task', 'comment', 'attachment')"))
                    & col("work_order_id").is_not_null()
                    & col("parent_type").is_distinct_from("project")
                    & col("work_order_id").is_in(orders),
            ]
        };
        if actor.allows("see_reports") {
            branches.push(kind.eq("report") & id.is_in(Report::for_requester(&actor).select_column(Report::id)));
        }
        let mut total = 0;
        for branch in &branches {
            total += query.clone().filter(branch.clone()).count().await?;
        }
        let query = query.filter(db::any(branches));
        let rows: Vec<ActivityRecord> = query
            .select(["id", "actor_membership_id", "action", "record_type", "record_id", "occurred_at",
                "before_values", "after_values", "created_at", "updated_at"])
            .order_by(col("occurred_at").desc()).order_by(db::raw!("id::text COLLATE \"C\"").asc())
            .offset(page.offset).limit(page.limit).get().await?;
        let names = member_names(organisation, rows.iter().map(|row| row.actor_membership_id)).await?;
        let items = rows.into_iter().map(|row| {
            let name = names.get(&row.actor_membership_id).ok_or(Problem::Internal)?;
            let show_email = row.record_type != "membership" || actor.allows("manage_memberships");
            Ok(json!({
                "id": row.id.to_string(), "actor": reference(row.actor_membership_id, name),
                "action": row.action, "record": {"type": row.record_type, "id": row.record_id.to_string()},
                "occurredAt": instant(row.occurred_at), "before": values(row.before_values, show_email),
                "after": values(row.after_values, show_email),
                "createdAt": instant(row.created_at), "updatedAt": instant(row.updated_at),
            }))
        }).collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    }).await
}

fn values(value: Option<db::Json<Value>>, show_email: bool) -> Option<Value> {
    value.map(|db::Json(mut value)| {
        if !show_email && let Some(fields) = value.as_object_mut() {
            fields.remove("email");
        }
        value
    })
}
