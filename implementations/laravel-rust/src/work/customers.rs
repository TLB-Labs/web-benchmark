use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::db;
use laravel::http::Response;

use crate::clock::command_time;
use crate::directory::{get_page, page_json, record};
use crate::models::User;
use crate::problem::{Problem, empty, json_response};
use crate::wire::{
    self,
    work::{CustomerInput, RecordPage},
};

use super::models::{Customer, Project};
use super::{WorkPolicy, created, differences, read, reads, required, visible_customers, write};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let filters = RecordPage::read(request.uri(), true)?;
        let mut query = visible_customers(&actor);
        if filters.state != "all" {
            query = query.filter(Customer::state.eq(filters.state));
        }
        if let Some(search) = filters.search {
            let pattern = search_pattern(&search);
            query = query.filter(db::raw!(
                "translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE \"C\" LIKE {pattern} ESCAPE '!'"
            ));
        }
        let (rows, total) = get_page(query, &filters.page).await?;
        let items = rows.iter().map(reads::customer_summary).collect();
        Ok(json_response(200, page_json(items, filters.page, total)))
    }).await
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let id = wire::path_id(request.uri(), 4, "customerId")?;
        let customer = required(visible_customers(&actor), id).await?;
        wire::no_query(request.uri())?;
        Ok(json_response(200, reads::customer_detail(&customer)))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        actor.authorize(WorkPolicy::manage_customers, ()).await?;
        let input = CustomerInput::read(request, true).await?;
        let organisation = actor.membership.organisation_id;
        let now = command_time();
        let customer = Customer::create()
            .organisation_id(organisation)
            .name(input.name.unwrap())
            .contact_name(input.contact_name.flatten())
            .email(input.email.flatten())
            .phone(input.phone.flatten())
            .postal_address(input.postal_address.flatten())
            .notes(input.notes.flatten())
            .created_at(now)
            .updated_at(now)
            .await?;
        record(
            &actor.membership,
            "created",
            "customer",
            customer.id,
            now,
            (None, Some(customer.values())),
        )
        .await?;
        if !actor.allows("see_all_work") {
            return Ok(empty(201));
        }
        Ok(created(
            organisation,
            "customers",
            customer.id,
            reads::customer_detail(&customer),
        ))
    })
    .await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let id = wire::path_id(request.uri(), 4, "customerId")?;
        let mut customer = required(visible_customers(&actor).lock_for_update(), id).await?;
        actor.authorize(WorkPolicy::manage_customers, ()).await?;
        let input = CustomerInput::read(request, false).await?;
        Problem::StaleVersion.require(input.version == Some(customer.version))?;

        if input.state.as_ref() == Some(&customer.state) {
            return Ok(json_response(200, reads::customer_detail(&customer)));
        }
        Problem::Lifecycle
            .require(customer.state == "active" || input.state.as_deref() == Some("active"))?;
        let action = match input.state.as_deref() {
            Some("archived") => {
                Problem::Lifecycle.require(
                    !Project::in_organisation(customer.organisation_id)
                        .filter(Project::customer_id.eq(id) & Project::state.ne("archived"))
                        .exists()
                        .await?,
                )?;
                "archived"
            }
            Some("active") => "restored",
            _ => "updated",
        };

        let before = customer.values();
        customer.name = input.name.unwrap_or(customer.name);
        customer.contact_name = input.contact_name.unwrap_or(customer.contact_name);
        customer.email = input.email.unwrap_or(customer.email);
        customer.phone = input.phone.unwrap_or(customer.phone);
        customer.postal_address = input.postal_address.unwrap_or(customer.postal_address);
        customer.notes = input.notes.unwrap_or(customer.notes);
        customer.state = input.state.unwrap_or(customer.state);
        let changes = differences(&before, &customer.values());
        if changes.changed() {
            customer.version += 1;
            customer.updated_at = command_time();
            Customer::in_organisation(customer.organisation_id)
                .filter(Customer::id.eq(id))
                .update()
                .name(&customer.name)
                .contact_name(&customer.contact_name)
                .email(&customer.email)
                .phone(&customer.phone)
                .postal_address(&customer.postal_address)
                .notes(&customer.notes)
                .state(&customer.state)
                .version(customer.version)
                .updated_at(customer.updated_at)
                .await?;
            record(
                &actor.membership,
                action,
                "customer",
                id,
                customer.updated_at,
                changes.values(),
            )
            .await?;
        }
        Ok(json_response(200, reads::customer_detail(&customer)))
    })
    .await
}

pub fn search_pattern(search: &str) -> String {
    let mut pattern = String::with_capacity(search.len() + 2);
    pattern.push('%');
    for c in search.chars() {
        if matches!(c, '!' | '%' | '_') {
            pattern.push('!');
        }
        pattern.push(c.to_ascii_lowercase());
    }
    pattern.push('%');
    pattern
}
