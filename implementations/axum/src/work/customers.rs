use axum::{
    Json,
    extract::{Request, State},
    http::Uri,
    response::Response,
};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{FromRow, PgConnection};

use super::{
    Query, body, created, guard, input, page, read_scope, search_pattern, visible_customer,
    write_scope,
};
use crate::{
    AppState,
    auth::SignedIn,
    db::{Change, Changes, Versioned},
    directory::Access,
    problem::{Kind, Result},
    wire::{self, Fields, Page, PageQuery},
};

#[derive(FromRow, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Summary {
    #[sqlx(flatten)]
    #[serde(flatten)]
    versioned: Versioned,
    name: String,
    pub state: String,
}

#[derive(Default, FromRow, Serialize)]
#[serde(rename_all = "camelCase")]
struct Contact {
    contact_name: Option<String>,
    email: Option<String>,
    phone: Option<String>,
    postal_address: Option<String>,
    notes: Option<String>,
}

#[derive(FromRow, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Customer {
    #[sqlx(flatten)]
    #[serde(flatten)]
    summary: Summary,
    #[sqlx(flatten)]
    #[serde(flatten)]
    contact: Contact,
}

impl Customer {
    pub fn state(&self) -> &str {
        &self.summary.state
    }

    fn values(&self) -> Value {
        json!({
            "name": self.summary.name, "state": self.summary.state,
            "contactName": self.contact.contact_name, "email": self.contact.email,
            "phone": self.contact.phone, "postalAddress": self.contact.postal_address,
            "notes": self.contact.notes,
        })
    }
}

struct Input {
    name: Option<String>,
    contact_name: Option<Option<String>>,
    email: Option<Option<String>>,
    phone: Option<Option<String>>,
    postal_address: Option<Option<String>>,
    notes: Option<Option<String>>,
}

impl Input {
    fn read(fields: &mut Fields, create: bool) -> Self {
        Self {
            name: fields.read(create, "name", input::name),
            contact_name: fields.optional(
                "contactName",
                wire::nullable(|value| wire::name(value, 120)),
            ),
            email: fields.optional("email", wire::nullable(wire::email)),
            phone: fields.optional("phone", wire::nullable(input::phone)),
            postal_address: fields.optional(
                "postalAddress",
                wire::nullable(|value| input::multiline(value, 500)),
            ),
            notes: fields.optional("notes", wire::nullable(input::description)),
        }
    }

    fn changes_details(&self) -> bool {
        self.name.is_some()
            || self.contact_name.is_some()
            || self.email.is_some()
            || self.phone.is_some()
            || self.postal_address.is_some()
            || self.notes.is_some()
    }

    fn apply(self, name: &mut String, contact: &mut Contact) {
        if let Some(value) = self.name {
            *name = value;
        }
        if let Some(value) = self.contact_name {
            contact.contact_name = value;
        }
        if let Some(value) = self.email {
            contact.email = value;
        }
        if let Some(value) = self.phone {
            contact.phone = value;
        }
        if let Some(value) = self.postal_address {
            contact.postal_address = value;
        }
        if let Some(value) = self.notes {
            contact.notes = value;
        }
    }
}

pub async fn find(conn: &mut PgConnection, access: &Access, id: i64) -> Result<Customer> {
    find_visible(conn, access, id, "").await
}

pub(super) async fn lock_shared(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
) -> Result<Customer> {
    find_visible(conn, access, id, " FOR SHARE OF c").await
}

async fn find_visible(
    conn: &mut PgConnection,
    access: &Access,
    id: i64,
    lock_clause: &'static str,
) -> Result<Customer> {
    let mut query = Query::new("SELECT c.* FROM customers c WHERE c.organisation_id = ");
    query
        .push_bind(access.organisation_id)
        .push(" AND c.id = ")
        .push_bind(id);
    visible_customer(&mut query, access);
    query.push(lock_clause);
    query
        .build_query_as()
        .fetch_optional(conn)
        .await?
        .ok_or_else(|| Kind::NotFound.into())
}

pub async fn list(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Page<Summary>>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let (params, filters) = PageQuery::with_filters(
        &uri,
        &[("state", input::archive_filter), ("q", input::query_search)],
    )?;
    let pattern = filters.get("q").map(|text| search_pattern(text));
    let result = page(
        &mut tx,
        &params,
        "SELECT c.id, c.created_at, c.updated_at, c.version, c.name, c.state ",
        |query| {
            query.push("FROM customers c WHERE c.organisation_id = ").push_bind(access.organisation_id);
            visible_customer(query, &access);
            let state = params.state.as_deref().unwrap_or("active");
            if state != "all" { query.push(" AND c.state = ").push_bind(state); }
            if let Some(pattern) = &pattern {
                query.push(r#" AND translate(c.name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE "#)
                    .push_bind(pattern.as_str());
            }
        },
        r#" ORDER BY c.created_at DESC, c.id::text COLLATE "C""#,
    ).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub async fn get(
    State(state): State<AppState>,
    actor: SignedIn,
    uri: Uri,
) -> Result<Json<Customer>> {
    let (mut tx, access) = read_scope(&state, &actor, &uri).await?;
    let customer = find(&mut tx, &access, wire::path_id(&uri, 4, "customerId")?).await?;
    wire::no_query(&uri)?;
    tx.commit().await?;
    Ok(Json(customer))
}

pub async fn create(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Response> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    access.require("manage_customers")?;
    let mut fields = Fields::new(body(request).await?)?;
    let input = Input::read(&mut fields, true);
    fields.finish()?;
    let mut name = String::new();
    let mut contact = Contact::default();
    input.apply(&mut name, &mut contact);

    let activity = access.activity();
    let customer: Customer = sqlx::query_as(
        "INSERT INTO customers (organisation_id, name, contact_name, email, phone, postal_address, notes, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8) RETURNING *",
    ).bind(access.organisation_id).bind(name).bind(contact.contact_name).bind(contact.email)
        .bind(contact.phone).bind(contact.postal_address).bind(contact.notes).bind(activity.at)
        .fetch_one(&mut *tx).await?;
    let id = customer.summary.versioned.record.id;
    activity
        .record(&mut tx, "customer", id, Change::Created(customer.values()))
        .await?;
    tx.commit().await?;
    Ok(created(
        &access,
        "customers",
        id,
        access.grants("see_all_work").then_some(customer),
    ))
}

pub async fn update(
    State(state): State<AppState>,
    actor: SignedIn,
    request: Request,
) -> Result<Json<Customer>> {
    let (mut tx, access) = write_scope(&state, &actor, request.uri()).await?;
    let id = wire::path_id(request.uri(), 4, "customerId")?;
    let mut customer = find_visible(&mut tx, &access, id, " FOR NO KEY UPDATE OF c").await?;
    access.require("manage_customers")?;
    let mut fields = Fields::new(body(request).await?)?;
    let version = fields.required("version", wire::version);
    let state = fields.optional("state", |value| wire::choice(value, input::ARCHIVE_STATES));
    let input = Input::read(&mut fields, false);
    fields.finish()?;
    input::combination(state.is_some() != input.changes_details())?;
    customer
        .summary
        .versioned
        .check(version.expect("validated version"))?;

    let next_state = state.as_deref().unwrap_or(customer.state());
    guard(
        customer.state() == "active" || state.is_some(),
        Kind::LifecycleConflict,
    )?;
    if next_state == "archived" && customer.state() != next_state {
        let has_active_projects: bool = sqlx::query_scalar(
            "SELECT EXISTS (SELECT 1 FROM projects WHERE organisation_id = $1 AND customer_id = $2 AND state = 'active')",
        ).bind(access.organisation_id).bind(id).fetch_one(&mut *tx).await?;
        guard(!has_active_projects, Kind::LifecycleConflict)?;
    }

    let before = customer.values();
    let action = match state.as_deref() {
        Some("archived") => "archived",
        Some("active") => "restored",
        _ => "updated",
    };
    if let Some(state) = state {
        customer.summary.state = state;
    }
    input.apply(&mut customer.summary.name, &mut customer.contact);
    if let Some(change) = Changes::between(before, customer.values()).into_change(action) {
        let activity = access.activity();
        customer = sqlx::query_as(
            "UPDATE customers SET name = $3, contact_name = $4, email = $5, phone = $6,
             postal_address = $7, notes = $8, state = $9, version = version + 1, updated_at = $10
             WHERE organisation_id = $1 AND id = $2 RETURNING *",
        )
        .bind(access.organisation_id)
        .bind(id)
        .bind(customer.summary.name)
        .bind(customer.contact.contact_name)
        .bind(customer.contact.email)
        .bind(customer.contact.phone)
        .bind(customer.contact.postal_address)
        .bind(customer.contact.notes)
        .bind(customer.summary.state)
        .bind(activity.at)
        .fetch_one(&mut *tx)
        .await?;
        activity.record(&mut tx, "customer", id, change).await?;
    }
    tx.commit().await?;
    Ok(Json(customer))
}
