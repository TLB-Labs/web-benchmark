mod attachments;
mod comments;

use axum::{Router, handler::Handler, http::Uri, routing::get};
use serde_json::{Value, json};
use sqlx::PgConnection;

use super::{
    Query, input,
    orders::{self, Order},
    projects,
    tasks::{self, Task},
};
use crate::{
    AppState,
    db::WorkAncestry,
    directory::Access,
    problem::{Kind, Result},
    wire::{self, Check, PageQuery, QueryCheck},
};

pub fn routes() -> Router<AppState> {
    Router::new()
        .route(
            "/organisations/{organisationId}/comments",
            get(comments::list).post(comments::create),
        )
        .route(
            "/organisations/{organisationId}/comments/{commentId}",
            axum::routing::patch(comments::update).delete(comments::delete),
        )
        .route(
            "/organisations/{organisationId}/attachments",
            get(attachments::list)
                .post(attachments::create.layer(axum::extract::DefaultBodyLimit::max(10_065_536))),
        )
        .route(
            "/organisations/{organisationId}/attachments/{attachmentId}",
            get(attachments::download).delete(attachments::delete),
        )
}

#[derive(Clone, Copy)]
enum ParentKind {
    Project,
    WorkOrder,
    Task,
}

impl ParentKind {
    fn parse(value: &str, allow_project: bool) -> Check<Self> {
        match value {
            "project" if allow_project => Ok(Self::Project),
            "work_order" => Ok(Self::WorkOrder),
            "task" => Ok(Self::Task),
            _ => Err("invalid_value"),
        }
    }

    fn name(self) -> &'static str {
        match self {
            Self::Project => "project",
            Self::WorkOrder => "work_order",
            Self::Task => "task",
        }
    }

    fn column(self) -> &'static str {
        match self {
            Self::Project => "project_id",
            Self::WorkOrder => "work_order_id",
            Self::Task => "task_id",
        }
    }
}

#[derive(Clone, Copy)]
struct ParentRef {
    kind: ParentKind,
    id: i64,
}

impl ParentRef {
    fn from_columns(project: Option<i64>, order: Option<i64>, task: Option<i64>) -> Self {
        match (project, order, task) {
            (Some(id), None, None) => Self {
                kind: ParentKind::Project,
                id,
            },
            (None, Some(id), None) => Self {
                kind: ParentKind::WorkOrder,
                id,
            },
            (None, None, Some(id)) => Self {
                kind: ParentKind::Task,
                id,
            },
            _ => unreachable!("canonical parent constraint"),
        }
    }

    fn project_id(self) -> Option<i64> {
        matches!(self.kind, ParentKind::Project).then_some(self.id)
    }

    fn work_order_id(self) -> Option<i64> {
        matches!(self.kind, ParentKind::WorkOrder).then_some(self.id)
    }

    fn task_id(self) -> Option<i64> {
        matches!(self.kind, ParentKind::Task).then_some(self.id)
    }

    fn render(self) -> Value {
        json!({"type": self.kind.name(), "id": self.id.to_string()})
    }

    fn filter(self, query: &mut Query, organisation: i64) {
        query
            .push(" WHERE r.organisation_id = ")
            .push_bind(organisation)
            .push(" AND r.")
            .push(self.kind.column())
            .push(" = ")
            .push_bind(self.id);
    }

    async fn resolve(self, conn: &mut PgConnection, access: &Access) -> Result<Parent> {
        let (project_id, order, task) = match self.kind {
            ParentKind::Project => (
                projects::find(conn, access, self.id).await?.id(),
                None,
                None,
            ),
            ParentKind::WorkOrder => {
                let order = orders::find(conn, access, self.id).await?;
                (order.project_id(), Some(order), None)
            }
            ParentKind::Task => {
                let task = tasks::find(conn, access, self.id).await?.task;
                let order = orders::find(conn, access, task.work_order_id).await?;
                (order.project_id(), Some(order), Some(task))
            }
        };
        Ok(Parent {
            reference: self,
            project_id,
            order,
            task,
        })
    }
}

struct Parent {
    reference: ParentRef,
    project_id: i64,
    order: Option<Order>,
    task: Option<Task>,
}

impl Parent {
    async fn lock(self, conn: &mut PgConnection, access: &Access) -> Result<Self> {
        if let Some(order) = &self.order {
            let order = orders::lock(conn, access, order.id()).await?;
            let task = match self.task {
                Some(task) => Some(tasks::find(conn, access, task.id()).await?.task),
                None => None,
            };
            Ok(Self {
                order: Some(order),
                task,
                ..self
            })
        } else {
            projects::lock(conn, access, self.project_id).await?;
            Ok(self)
        }
    }

    async fn require_writable(&self, conn: &mut PgConnection, access: &Access) -> Result<()> {
        projects::find(conn, access, self.project_id)
            .await?
            .ensure_active()?;
        if self
            .order
            .as_ref()
            .is_some_and(|order| matches!(order.state(), "closed" | "cancelled"))
        {
            return Err(Kind::LifecycleConflict.into());
        }
        Ok(())
    }

    fn ancestry(&self) -> WorkAncestry {
        WorkAncestry {
            parent_type: self.reference.kind.name(),
            parent_id: self.reference.id,
            work_order_id: self.order.as_ref().map(Order::id),
        }
    }
}

async fn parent_page(
    conn: &mut PgConnection,
    access: &Access,
    uri: &Uri,
    allow_project: bool,
) -> Result<(ParentRef, PageQuery)> {
    let type_check: QueryCheck = if allow_project {
        |value| ParentKind::parse(value, true).map(|_| ())
    } else {
        |value| ParentKind::parse(value, false).map(|_| ())
    };
    let filters = [("parentType", type_check), ("parentId", input::query_id)];
    let values = wire::required_query(uri, &filters, &["parentType", "parentId"])?;
    let parent = ParentRef {
        kind: ParentKind::parse(&values["parentType"], allow_project)
            .expect("validated parent type"),
        id: values["parentId"].parse().expect("validated parent ID"),
    };
    parent.resolve(conn, access).await?;
    let (page, _) = PageQuery::with_filters(uri, &filters)?;
    Ok((parent, page))
}
