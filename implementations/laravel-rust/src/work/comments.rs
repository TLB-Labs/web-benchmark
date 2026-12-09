use laravel::Result;
use laravel::auth::{Authenticated, Authorizable};
use laravel::axum::extract::Request;
use laravel::db::Builder;
use laravel::http::Response;
use laravel::model::model;
use laravel::time::Timestamp;
use serde_json::{Value, json};

use crate::clock::{command_time, instant};
use crate::directory::{Member, get_page, page_json, record_with_ancestry, reference};
use crate::models::User;
use crate::problem::{Problem, empty, json_response};
use crate::wire::{
    self,
    contributions::{self, COMMENT_PARENTS, ParentInput},
};

use super::models::{Task, UNFINISHED_TASK_STATES};
use super::notifications::{Event, NotificationBatch};
use super::parents::{ContributionPolicy, Parent, VisibleParent};
use super::{created, read, reads::member_names, required, write};

#[model]
pub struct Comment {
    pub id: i64,
    pub organisation_id: i64,
    pub author_membership_id: i64,
    pub work_order_id: Option<i64>,
    pub task_id: Option<i64>,
    pub body: String,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Comment {
    fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    fn parent(&self) -> Parent {
        Parent::from_columns(None, self.work_order_id, self.task_id)
    }

    fn json(&self, name: &str) -> Value {
        json!({
            "id": self.id.to_string(), "parent": self.parent().json(), "body": self.body,
            "author": reference(self.author_membership_id, name), "version": self.version,
            "createdAt": instant(self.created_at), "updatedAt": instant(self.updated_at),
        })
    }

    fn values(&self) -> Value {
        json!({"parent": self.parent().json(), "authorId": self.author_membership_id.to_string()})
    }
}

pub async fn index(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    read(user, request, |actor, request| async move {
        let input = ParentInput::query(request.uri(), COMMENT_PARENTS)?;
        let parent = Parent::from_input(&input.kind, input.id);
        parent.resolve(&actor).await?;
        let page = ParentInput::page(request.uri(), COMMENT_PARENTS)?;
        let organisation = actor.membership.organisation_id;
        let query = Comment::in_organisation(organisation).filter(match parent {
            Parent::Task(id) => Comment::task_id.eq(id),
            Parent::WorkOrder(id) => Comment::work_order_id.eq(id),
            Parent::Project(_) => unreachable!(),
        });
        let (rows, total) = get_page(query, &page).await?;
        let names = member_names(
            organisation,
            rows.iter().map(|row| row.author_membership_id),
        )
        .await?;
        let items = rows
            .into_iter()
            .map(|row| {
                Ok(row.json(
                    names
                        .get(&row.author_membership_id)
                        .ok_or(Problem::Internal)?,
                ))
            })
            .collect::<Result<_>>()?;
        Ok(json_response(200, page_json(items, page, total)))
    })
    .await
}

pub async fn create(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    let name = user.name.clone();
    write(user, request, |actor, request| async move {
        actor.authorize(ContributionPolicy::contribute, ()).await?;
        let (input, body) = contributions::comment_create(request).await?;
        let parent = Parent::from_input(&input.kind, input.id);
        let target = parent.resolve(&actor).await?.lock(&actor).await?;
        let organisation = actor.membership.organisation_id;
        target.writable(organisation).await?;
        let (_, order, task) = parent.columns();
        let now = command_time();
        let comment = Comment::create()
            .organisation_id(organisation)
            .author_membership_id(actor.membership.id)
            .work_order_id(order)
            .task_id(task)
            .body(body)
            .created_at(now)
            .updated_at(now)
            .await?;
        record_with_ancestry(
            &actor.membership,
            "created",
            ("comment", comment.id),
            now,
            (None, Some(comment.values())),
            Some(target.ancestry()),
        )
        .await?;
        notify(&actor, &target, comment.id, now).await?;
        Ok(created(
            organisation,
            "comments",
            comment.id,
            comment.json(&name),
        ))
    })
    .await
}

async fn notify(actor: &Member, target: &VisibleParent, id: i64, now: Timestamp) -> Result<()> {
    let order = target
        .order
        .as_ref()
        .expect("comment parent has a work order");
    let mut recipients = vec![order.owner_membership_id];
    if let Some(task) = target.task.as_ref() {
        recipients.extend(task.assignee_membership_id);
    } else {
        let tasks = Task::for_order(order)
            .filter(
                Task::state.is_in(UNFINISHED_TASK_STATES)
                    & Task::assignee_membership_id.is_not_null(),
            )
            .get()
            .await?;
        recipients.extend(tasks.iter().filter_map(|task| task.assignee_membership_id));
    }
    let mut batch = NotificationBatch::default();
    batch.add(recipients, Event::comment(id, order, target.task.as_ref()));
    batch.dispatch(actor, now).await
}

async fn target(actor: &Member, id: i64) -> Result<(Comment, VisibleParent)> {
    let comments = Comment::in_organisation(actor.membership.organisation_id);
    let comment = required(comments.clone(), id).await?;
    let parent = comment.parent().resolve(actor).await?.lock(actor).await?;
    Ok((required(comments, id).await?, parent))
}

pub async fn patch(Authenticated(user): Authenticated<User>, request: Request) -> Result<Response> {
    let name = user.name.clone();
    write(user, request, |actor, request| async move {
        let (mut comment, parent) =
            target(&actor, wire::path_id(request.uri(), 4, "commentId")?).await?;
        actor
            .authorize(
                ContributionPolicy::edit_comment,
                comment.author_membership_id,
            )
            .await?;
        let (version, body) = contributions::comment_patch(request).await?;
        Problem::StaleVersion.require(comment.version == version)?;
        parent.writable(comment.organisation_id).await?;
        if body != comment.body {
            let now = command_time();
            comment.version += 1;
            comment.body = body;
            comment.updated_at = now;
            Comment::in_organisation(comment.organisation_id)
                .filter(Comment::id.eq(comment.id))
                .update()
                .body(comment.body.clone())
                .version(comment.version)
                .updated_at(now)
                .await?;
            record_with_ancestry(
                &actor.membership,
                "updated",
                ("comment", comment.id),
                now,
                (Some(json!({})), Some(json!({}))),
                Some(parent.ancestry()),
            )
            .await?;
        }
        Ok(json_response(200, comment.json(&name)))
    })
    .await
}

pub async fn delete(
    Authenticated(user): Authenticated<User>,
    request: Request,
) -> Result<Response> {
    write(user, request, |actor, request| async move {
        let (comment, parent) =
            target(&actor, wire::path_id(request.uri(), 4, "commentId")?).await?;
        actor
            .authorize(ContributionPolicy::remove, comment.author_membership_id)
            .await?;
        Problem::StaleVersion.require(comment.version == wire::deletion_version(request.uri())?)?;
        parent.writable(comment.organisation_id).await?;
        remove(&actor, &comment, parent.ancestry(), command_time()).await?;
        Ok(empty(204))
    })
    .await
}

pub async fn delete_for_task(actor: &Member, task: &Task, now: Timestamp) -> Result<()> {
    let parent = Parent::Task(task.id);
    let comments = Comment::in_organisation(task.organisation_id)
        .filter(Comment::task_id.eq(task.id))
        .order_by(Comment::id.asc())
        .get()
        .await?;
    for comment in comments {
        remove(
            actor,
            &comment,
            parent.ancestry(Some(task.work_order_id)),
            now,
        )
        .await?;
    }
    Ok(())
}

async fn remove(
    actor: &Member,
    comment: &Comment,
    ancestry: crate::directory::Ancestry,
    now: Timestamp,
) -> Result<()> {
    Comment::in_organisation(comment.organisation_id)
        .filter(Comment::id.eq(comment.id))
        .delete()
        .await?;
    record_with_ancestry(
        &actor.membership,
        "deleted",
        ("comment", comment.id),
        now,
        (Some(comment.values()), None),
        Some(ancestry),
    )
    .await
}
