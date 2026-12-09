use laravel::Result;
use laravel::auth::policy;
use serde_json::{Value, json};

use crate::directory::{Ancestry, Member};
use crate::problem::Problem;

use super::models::{Customer, Project, Task, WorkOrder};
use super::{lock_order, required, visible_orders, visible_projects, visible_tasks};

#[derive(Clone, Copy)]
pub enum Parent {
    Project(i64),
    WorkOrder(i64),
    Task(i64),
}

impl Parent {
    pub fn from_input(kind: &str, id: i64) -> Self {
        match kind {
            "project" => Self::Project(id),
            "work_order" => Self::WorkOrder(id),
            "task" => Self::Task(id),
            _ => unreachable!("validated parent type"),
        }
    }

    pub fn from_columns(project: Option<i64>, order: Option<i64>, task: Option<i64>) -> Self {
        match (project, order, task) {
            (Some(id), None, None) => Self::Project(id),
            (None, Some(id), None) => Self::WorkOrder(id),
            (None, None, Some(id)) => Self::Task(id),
            _ => unreachable!("canonical parent constraint"),
        }
    }

    pub fn columns(self) -> (Option<i64>, Option<i64>, Option<i64>) {
        match self {
            Self::Project(id) => (Some(id), None, None),
            Self::WorkOrder(id) => (None, Some(id), None),
            Self::Task(id) => (None, None, Some(id)),
        }
    }

    fn reference(self) -> (&'static str, i64) {
        match self {
            Self::Project(id) => ("project", id),
            Self::WorkOrder(id) => ("work_order", id),
            Self::Task(id) => ("task", id),
        }
    }

    pub fn json(self) -> Value {
        let (kind, id) = self.reference();
        json!({"type": kind, "id": id.to_string()})
    }

    pub async fn resolve(self, actor: &Member) -> Result<VisibleParent> {
        match self {
            Self::Project(id) => {
                required(visible_projects(actor), id).await?;
                Ok(VisibleParent {
                    parent: self,
                    project_id: id,
                    order: None,
                    task: None,
                })
            }
            Self::WorkOrder(id) => {
                let order = required(visible_orders(actor), id).await?;
                Ok(VisibleParent {
                    parent: self,
                    project_id: order.project_id,
                    order: Some(order),
                    task: None,
                })
            }
            Self::Task(id) => {
                let task = required(visible_tasks(actor), id).await?;
                let order = required(visible_orders(actor), task.work_order_id).await?;
                Ok(VisibleParent {
                    parent: self,
                    project_id: order.project_id,
                    order: Some(order),
                    task: Some(task),
                })
            }
        }
    }

    pub fn ancestry(self, work_order_id: Option<i64>) -> Ancestry {
        let (parent_type, parent_id) = self.reference();
        Ancestry {
            parent_type,
            parent_id,
            work_order_id,
        }
    }
}

pub struct VisibleParent {
    parent: Parent,
    project_id: i64,
    pub order: Option<WorkOrder>,
    pub task: Option<Task>,
}

impl VisibleParent {
    pub fn ancestry(&self) -> Ancestry {
        self.parent
            .ancestry(self.order.as_ref().map(|order| order.id))
    }

    pub async fn lock(mut self, actor: &Member) -> Result<Self> {
        if let Some(order) = &self.order {
            self.order = Some(lock_order(actor, order.id).await?);
            if let Some(task) = &self.task {
                self.task = Some(required(visible_tasks(actor), task.id).await?);
            }
        } else {
            let visible = visible_projects(actor).filter(Project::id.eq(self.project_id));
            visible
                .clone()
                .lock_for_update()
                .first()
                .await?
                .ok_or(Problem::NotFound)?;
            if !actor.allows("see_all_work") {
                Problem::NotFound.require(visible.exists().await?)?;
            }
        }
        Ok(self)
    }

    pub async fn writable(&self, organisation: i64) -> Result<()> {
        let project = required(Project::in_organisation(organisation), self.project_id).await?;
        let customer =
            required(Customer::in_organisation(organisation), project.customer_id).await?;
        Problem::Lifecycle.require(project.state == "active" && customer.state == "active")?;
        Problem::Lifecycle.require(
            self.order
                .as_ref()
                .is_none_or(|order| !matches!(order.state.as_str(), "closed" | "cancelled")),
        )
    }
}

pub struct ContributionPolicy;

#[policy]
impl ContributionPolicy {
    pub fn contribute(actor: &Member) -> bool {
        actor.allows("contribute")
    }

    pub fn edit_comment(actor: &Member, author: i64) -> bool {
        actor.membership.id == author && actor.allows("contribute")
    }

    pub fn remove(actor: &Member, contributor: i64) -> bool {
        actor.membership.id == contributor || actor.allows("manage_work_orders")
    }
}
