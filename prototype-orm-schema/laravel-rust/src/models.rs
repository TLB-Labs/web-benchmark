use laravel::model::{BelongsTo, HasMany, model};
use laravel::time::Timestamp;

#[model]
pub struct Organisation {
    pub id: i64,
    pub name: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model]
pub struct Membership {
    pub id: i64,
    pub organisation_id: i64,
    pub invited_email: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model]
pub struct Project {
    pub id: i64,
    pub organisation_id: i64,
    pub title: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model]
pub struct WorkOrderCounter {
    pub id: i64,
    pub organisation_id: i64,
    #[default]
    pub last_number: i64,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model]
pub struct WorkOrder {
    pub id: i64,
    pub organisation_id: i64,
    pub project_id: i64,
    pub owner_membership_id: i64,
    pub number: i64,
    pub title: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
    #[has_many]
    pub tasks: HasMany<Task>,
    #[has_many]
    pub comments: HasMany<Comment>,
}

#[model]
pub struct Task {
    pub id: i64,
    pub organisation_id: i64,
    pub work_order_id: i64,
    pub assignee_membership_id: Option<i64>,
    pub title: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
    #[belongs_to]
    pub work_order: BelongsTo<WorkOrder>,
    #[has_many]
    pub comments: HasMany<Comment>,
}

#[model]
pub struct Comment {
    pub id: i64,
    pub organisation_id: i64,
    pub author_membership_id: i64,
    pub work_order_id: Option<i64>,
    pub task_id: Option<i64>,
    pub body: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
    #[belongs_to]
    pub work_order: BelongsTo<Option<WorkOrder>>,
    #[belongs_to]
    pub task: BelongsTo<Option<Task>>,
}

#[model]
pub struct Attachment {
    pub id: i64,
    pub organisation_id: i64,
    pub uploader_membership_id: i64,
    pub project_id: Option<i64>,
    pub work_order_id: Option<i64>,
    pub task_id: Option<i64>,
    pub object_key: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
    #[belongs_to]
    pub project: BelongsTo<Option<Project>>,
    #[belongs_to]
    pub work_order: BelongsTo<Option<WorkOrder>>,
    #[belongs_to]
    pub task: BelongsTo<Option<Task>>,
}
