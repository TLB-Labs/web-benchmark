pub mod attachments;
pub mod comments;
mod upload;

use axum::http::Uri;
use sea_orm::{ColumnTrait, DatabaseTransaction, QueryFilter, QuerySelect, SelectExt};
use serde_json::{Value, json};

use crate::{
    activity::Activity,
    directory::MembershipAccess,
    models::{project, task, work_order},
    problem::{Kind, Result},
    wire::{self, Check, PageQuery, QueryCheck},
    work,
};

#[derive(Clone, Copy)]
enum Parent {
    Project(i64),
    WorkOrder(i64),
    Task(i64),
}

impl Parent {
    fn parse(kind: &str, id: i64, allow_project: bool) -> Check<Self> {
        match kind {
            "project" if allow_project => Ok(Self::Project(id)),
            "work_order" => Ok(Self::WorkOrder(id)),
            "task" => Ok(Self::Task(id)),
            _ => Err("invalid_value"),
        }
    }

    fn from_columns(project: Option<i64>, order: Option<i64>, task: Option<i64>) -> Self {
        match (project, order, task) {
            (Some(id), None, None) => Self::Project(id),
            (None, Some(id), None) => Self::WorkOrder(id),
            (None, None, Some(id)) => Self::Task(id),
            _ => unreachable!("canonical parent constraint"),
        }
    }

    fn kind(self) -> &'static str {
        match self {
            Self::Project(_) => "project",
            Self::WorkOrder(_) => "work_order",
            Self::Task(_) => "task",
        }
    }

    fn id(self) -> i64 {
        match self {
            Self::Project(id) | Self::WorkOrder(id) | Self::Task(id) => id,
        }
    }

    fn render(self) -> Value {
        json!({"type": self.kind(), "id": self.id().to_string()})
    }

    async fn visible(
        self,
        db: &DatabaseTransaction,
        access: &MembershipAccess,
    ) -> Result<VisibleParent> {
        let (project, order, task) = match self {
            Self::Project(id) => {
                let project = work::visible_projects(access)
                    .filter(project::Column::Id.eq(id))
                    .one(db)
                    .await?
                    .ok_or(Kind::NotFound)?;
                (project.id, None, None)
            }
            Self::WorkOrder(id) => {
                let order = work::visible_order(db, access, id).await?;
                (order.project_id, Some(order), None)
            }
            Self::Task(id) => {
                let task = work::visible_task(db, access, id).await?;
                let order = work::task_order(db, &task).await?;
                (order.project_id, Some(order), Some(task))
            }
        };
        Ok(VisibleParent {
            reference: self,
            project,
            order,
            task,
        })
    }
}

struct VisibleParent {
    reference: Parent,
    project: i64,
    order: Option<work_order::Model>,
    task: Option<task::Model>,
}

impl VisibleParent {
    async fn check_writable(&self, db: &DatabaseTransaction, organisation: i64) -> Result<()> {
        let project = work::projects(organisation)
            .filter(project::Column::Id.eq(self.project))
            .one(db)
            .await?
            .ok_or(Kind::NotFound)?;
        work::require_active_project(db, &project).await?;
        self.check_order()
    }

    async fn lock(mut self, db: &DatabaseTransaction, access: &MembershipAccess) -> Result<Self> {
        if let Some(order) = &self.order {
            self.order = Some(work::lock_visible_order(db, access, order.id).await?);
            if let Some(task) = &self.task {
                self.task = Some(work::visible_task(db, access, task.id).await?);
            }
        } else {
            let visible =
                work::visible_projects(access).filter(project::Column::Id.eq(self.project));
            visible
                .clone()
                .lock_exclusive()
                .one(db)
                .await?
                .ok_or(Kind::NotFound)?;
            if !access.allows("see_all_work") && !visible.exists(db).await? {
                return Err(Kind::NotFound.into());
            }
        }
        Ok(self)
    }

    fn check_order(&self) -> Result<()> {
        work::lifecycle(
            self.order
                .as_ref()
                .is_none_or(|order| !matches!(order.state.as_str(), "closed" | "cancelled")),
        )
    }

    fn activity<'a>(&self, activity: Activity<'a>) -> Activity<'a> {
        activity.with_ancestry(
            self.reference.kind(),
            self.reference.id(),
            self.order.as_ref().map(|order| order.id),
        )
    }
}

async fn parent_page(
    db: &DatabaseTransaction,
    access: &MembershipAccess,
    uri: &Uri,
    allow_project: bool,
) -> Result<(Parent, PageQuery)> {
    let check_type: QueryCheck = if allow_project {
        |kind| Parent::parse(kind, 1, true).map(|_| ())
    } else {
        |kind| Parent::parse(kind, 1, false).map(|_| ())
    };
    let fields: [(&str, QueryCheck); 2] = [
        ("parentType", check_type),
        ("parentId", |id| wire::record_id(json!(id)).map(|_| ())),
    ];
    let values = wire::required_query(uri, &fields, &["parentType", "parentId"])?;
    let parent = Parent::parse(
        &values["parentType"],
        values["parentId"].parse().expect("validated parent ID"),
        allow_project,
    )
    .expect("validated parent type");
    parent.visible(db, access).await?;
    let (page, _) = PageQuery::with_filters(uri, &fields)?;
    Ok((parent, page))
}
