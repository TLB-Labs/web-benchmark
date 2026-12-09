use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::http::Response;

use crate::clock::command_time;
use crate::directory::{get_page, page_json, record};
use crate::models::User;
use crate::problem::{Problem, empty, json_response};
use crate::wire::{
    self,
    work::{ProjectInput, RecordPage},
};

use super::models::{Customer, Project, WorkOrder};
use super::{
    WorkPolicy, created, differences, read, reads, required, visible_customers, visible_projects,
    write,
};

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let filters = RecordPage::read(request.uri(), false)?;
        let mut query = visible_projects(&actor);
        if filters.state != "all" {
            query = query.filter(Project::state.eq(filters.state));
        }
        if let Some(customer_id) = filters.customer_id {
            query = query.filter(Project::customer_id.eq(customer_id));
        }
        let (rows, total) = get_page(query, &filters.page).await?;
        let customers = reads::customers(
            actor.membership.organisation_id,
            rows.iter().map(|project| project.customer_id),
        )
        .await?;
        let items = rows
            .iter()
            .map(|project| {
                let customer = customers
                    .get(&project.customer_id)
                    .ok_or(Problem::Internal)?;
                Ok(reads::project_summary(project, customer))
            })
            .collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, filters.page, total)))
    })
    .await
}

pub async fn show(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let id = wire::path_id(request.uri(), 4, "projectId")?;
        let project = required(visible_projects(&actor), id).await?;
        wire::no_query(request.uri())?;
        let customer = Customer::in_organisation(project.organisation_id);
        let customer = if input.state.as_deref() == Some("active") && project.state != "active" {
            customer.lock_for_update()
        } else {
            customer
        };
        let customer = required(customer, project.customer_id).await?;
        Ok(json_response(
            200,
            reads::project_detail(&project, &customer, &actor).await?,
        ))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        actor.authorize(WorkPolicy::manage_projects, ()).await?;
        let input = ProjectInput::read(request, true).await?;
        let organisation = actor.membership.organisation_id;
        let customer = required(
            visible_customers(&actor).lock_for_update(),
            input.customer_id.unwrap(),
        )
        .await?;
        Problem::Lifecycle.require(customer.state == "active")?;
        let now = command_time();
        let project = Project::create()
            .organisation_id(organisation)
            .customer_id(customer.id)
            .name(input.name.unwrap())
            .description(input.description.flatten())
            .budget_minor(input.budget_minor.unwrap())
            .created_at(now)
            .updated_at(now)
            .await?;
        record(
            &actor.membership,
            "created",
            "project",
            project.id,
            now,
            (None, Some(project.values())),
        )
        .await?;
        if !actor.allows("see_all_work") {
            return Ok(empty(201));
        }
        let value = reads::project_detail(&project, &customer, &actor).await?;
        Ok(created(organisation, "projects", project.id, value))
    })
    .await
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let id = wire::path_id(request.uri(), 4, "projectId")?;
        let mut project = required(visible_projects(&actor).lock_for_update(), id).await?;
        actor.authorize(WorkPolicy::manage_projects, ()).await?;
        let input = ProjectInput::read(request, false).await?;
        Problem::StaleVersion.require(input.version == Some(project.version))?;
        let customer = required(
            Customer::in_organisation(project.organisation_id),
            project.customer_id,
        )
        .await?;
        if input.state.as_ref() != Some(&project.state) {
            update(&actor, &mut project, &customer, input).await?;
        }
        Ok(json_response(
            200,
            reads::project_detail(&project, &customer, &actor).await?,
        ))
    })
    .await
}

async fn update(
    actor: &crate::directory::Member,
    project: &mut Project,
    customer: &Customer,
    input: ProjectInput,
) -> Result<()> {
    Problem::Lifecycle.require(
        customer.state == "active"
            && (project.state == "active" || input.state.as_deref() == Some("active")),
    )?;
    let action = match input.state.as_deref() {
        Some("archived") => {
            let orders = WorkOrder::in_organisation(project.organisation_id).filter(
                WorkOrder::project_id.eq(project.id)
                    & !WorkOrder::state.is_in(["closed", "cancelled"]),
            );
            Problem::Lifecycle.require(!orders.exists().await?)?;
            "archived"
        }
        Some("active") => "restored",
        _ => "updated",
    };
    let budget = input.budget_minor.unwrap_or(project.budget_minor);
    if budget < project.budget_minor {
        Problem::BudgetExceeded.require(i128::from(budget) >= reads::committed(project).await?)?;
    }
    let before = project.values();
    if let Some(name) = input.name {
        project.name = name;
    }
    if let Some(description) = input.description {
        project.description = description;
    }
    if let Some(state) = input.state {
        project.state = state;
    }
    project.budget_minor = budget;
    let changes = differences(&before, &project.values());
    if changes.changed() {
        project.version += 1;
        project.updated_at = command_time();
        Project::in_organisation(project.organisation_id)
            .filter(Project::id.eq(project.id))
            .update()
            .name(&project.name)
            .description(&project.description)
            .budget_minor(project.budget_minor)
            .state(&project.state)
            .version(project.version)
            .updated_at(project.updated_at)
            .await?;
        record(
            &actor.membership,
            action,
            "project",
            project.id,
            project.updated_at,
            changes.values(),
        )
        .await?;
    }
    Ok(())
}
