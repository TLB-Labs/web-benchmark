use laravel::db::Builder;
use laravel::model::model;
use laravel::time::{
    Timestamp,
    civil::{Date, DateTime},
};
use serde_json::{Value, json};

use crate::clock::{instant, schedule_instant};

pub const ORDER_STATES: [&str; 6] = [
    "draft",
    "approved",
    "in_progress",
    "completed",
    "closed",
    "cancelled",
];
pub const OPEN_ORDER_STATES: [&str; 3] = ["draft", "approved", "in_progress"];
pub const PRIORITIES: [&str; 4] = ["low", "normal", "high", "urgent"];
pub const UNFINISHED_TASK_STATES: [&str; 3] = ["to_do", "in_progress", "blocked"];

#[model]
pub struct Customer {
    pub id: i64,
    pub organisation_id: i64,
    pub name: String,
    pub contact_name: Option<String>,
    pub email: Option<String>,
    pub phone: Option<String>,
    pub postal_address: Option<String>,
    pub notes: Option<String>,
    #[default]
    pub state: String,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Customer {
    pub fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    pub fn values(&self) -> Value {
        json!({
            "name": self.name, "contactName": self.contact_name, "email": self.email,
            "phone": self.phone, "postalAddress": self.postal_address, "notes": self.notes,
            "state": self.state,
        })
    }
}

#[model]
pub struct Project {
    pub id: i64,
    pub organisation_id: i64,
    pub customer_id: i64,
    pub name: String,
    pub description: Option<String>,
    pub budget_minor: i64,
    #[default]
    pub state: String,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Project {
    pub fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    pub fn values(&self) -> Value {
        json!({
            "customerId": self.customer_id.to_string(), "name": self.name,
            "description": self.description, "budgetMinor": self.budget_minor.to_string(),
            "state": self.state,
        })
    }
}

#[model]
pub struct WorkOrder {
    pub id: i64,
    pub organisation_id: i64,
    pub project_id: i64,
    pub owner_membership_id: i64,
    pub number: i64,
    pub title: String,
    pub description: Option<String>,
    #[default]
    pub priority: String,
    pub due_date: Option<Date>,
    #[default]
    pub state: String,
    pub last_reason: Option<String>,
    pub approved_at: Option<Timestamp>,
    pub closed_at: Option<Timestamp>,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl WorkOrder {
    pub fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    pub fn is_open(&self) -> bool {
        OPEN_ORDER_STATES.contains(&self.state.as_str())
    }

    pub fn values(&self) -> Value {
        json!({
            "number": self.number, "projectId": self.project_id.to_string(), "title": self.title,
            "description": self.description, "priority": self.priority, "dueDate": self.due_date,
            "ownerId": self.owner_membership_id.to_string(), "state": self.state,
            "lastReason": self.last_reason, "closedAt": self.closed_at.map(instant),
        })
    }
}

#[model]
pub struct Task {
    pub id: i64,
    pub organisation_id: i64,
    pub work_order_id: i64,
    pub assignee_membership_id: Option<i64>,
    pub title: String,
    pub description: Option<String>,
    pub position: i32,
    pub estimated_minutes: i32,
    pub actual_minutes: Option<i32>,
    pub hourly_rate_minor: i64,
    pub scheduled_start: Option<DateTime>,
    pub scheduled_end: Option<DateTime>,
    #[default]
    pub state: String,
    pub last_reason: Option<String>,
    #[default]
    pub version: i32,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

impl Task {
    pub fn in_organisation(organisation: i64) -> Builder<Self> {
        Self::query().filter(Self::organisation_id.eq(organisation))
    }

    pub fn for_order(order: &WorkOrder) -> Builder<Self> {
        Self::in_organisation(order.organisation_id).filter(Self::work_order_id.eq(order.id))
    }

    pub fn value(minutes: i32, hourly_rate: i64) -> i64 {
        (i64::from(minutes) * hourly_rate + 30) / 60
    }

    pub fn estimated_value(&self) -> i64 {
        Self::value(self.estimated_minutes, self.hourly_rate_minor)
    }

    pub fn values(&self) -> Value {
        json!({
            "workOrderId": self.work_order_id.to_string(), "title": self.title,
            "description": self.description, "position": self.position,
            "estimatedMinutes": self.estimated_minutes, "actualMinutes": self.actual_minutes,
            "hourlyRateMinor": self.hourly_rate_minor.to_string(),
            "assigneeId": self.assignee_membership_id.map(|id| id.to_string()),
            "scheduledStart": self.scheduled_start.map(schedule_instant),
            "scheduledEnd": self.scheduled_end.map(schedule_instant),
            "lastReason": self.last_reason, "state": self.state,
        })
    }
}
