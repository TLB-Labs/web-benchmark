use std::sync::LazyLock;

use chrono::{Datelike, NaiveDate};
use regex::Regex;
use serde_json::Value;

use super::{ORDER_STATES, PRIORITIES};
use crate::{
    models::task,
    problem::{Problem, Result},
    repository::Instant,
    wire::{self, Check, Fields, QueryCheck},
};

const ARCHIVE_STATES: &[&str] = &["active", "archived"];
pub const ORDER_ACTIONS: &[&str] = &[
    "approve",
    "complete",
    "sign_off",
    "refuse_sign_off",
    "cancel",
];
pub const TASK_ACTIONS: &[&str] = &["start", "block", "unblock", "finish", "cancel"];

fn combination() -> Problem {
    Problem::body_field("", "invalid_combination")
}

fn minor_amount(value: Value, max: i64) -> Check<i64> {
    let text = wire::string(value)?;
    if text.is_empty()
        || (text.len() > 1 && text.starts_with('0'))
        || !text.bytes().all(|b| b.is_ascii_digit())
    {
        return Err("invalid_format");
    }
    text.parse::<i64>()
        .ok()
        .filter(|amount| *amount <= max)
        .ok_or("out_of_range")
}

fn phone(value: Value) -> Check<String> {
    static PHONE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\A\+[1-9][0-9]{1,14}\z").expect("phone pattern"));
    let value = wire::string(value)?;
    if PHONE.is_match(&value) {
        Ok(value)
    } else {
        Err("invalid_format")
    }
}

pub fn calendar_date(value: Value) -> Check<NaiveDate> {
    static DATE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z").expect("date pattern"));
    let value = wire::string(value)?;
    if !DATE.is_match(&value) {
        return Err("invalid_format");
    }
    value
        .parse::<NaiveDate>()
        .ok()
        .filter(|date| date.year() >= 1)
        .ok_or("invalid_format")
}

fn input_instant(value: Value) -> Check<Instant> {
    static INSTANT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](\.[0-9]{1,3})?(Z|[+-][0-9]{2}:[0-9]{2})\z").expect("instant pattern")
    });
    let value = wire::string(value)?;
    if !INSTANT.is_match(&value) || value.ends_with("-00:00") {
        return Err("invalid_format");
    }
    Instant::parse_from_rfc3339(&value)
        .ok()
        .filter(|instant| instant.year() >= 1 && (1..=9999).contains(&instant.to_utc().year()))
        .ok_or("invalid_format")
}

fn archive_state(value: Value) -> Check<String> {
    wire::choice(value, ARCHIVE_STATES)
}

pub struct CustomerInput {
    pub version: Option<i32>,
    pub state: Option<String>,
    pub name: Option<String>,
    pub contact_name: Option<Option<String>>,
    pub email: Option<Option<String>>,
    pub phone: Option<Option<String>>,
    pub postal_address: Option<Option<String>>,
    pub notes: Option<Option<String>>,
}

impl CustomerInput {
    pub fn read(value: Value, create: bool) -> Result<Self> {
        let mut fields = Fields::new(value)?;
        let mut input = Self {
            version: None,
            state: None,
            name: fields.field("name", create, |v| wire::name(v, 160)),
            contact_name: fields
                .optional("contactName", |v| wire::nullable(v, |v| wire::name(v, 120))),
            email: fields.optional("email", |v| wire::nullable(v, wire::email)),
            phone: fields.optional("phone", |v| wire::nullable(v, phone)),
            postal_address: fields.optional("postalAddress", |v| {
                wire::nullable(v, |v| wire::multiline(v, 500))
            }),
            notes: fields.optional("notes", |v| wire::nullable(v, |v| wire::multiline(v, 4000))),
        };
        if !create {
            input.version = fields.required("version", wire::version);
            input.state = fields.optional("state", archive_state);
        }
        fields.finish()?;
        let details = input.name.is_some()
            || input.contact_name.is_some()
            || input.email.is_some()
            || input.phone.is_some()
            || input.postal_address.is_some()
            || input.notes.is_some();
        if !create && details == input.state.is_some() {
            return Err(combination());
        }
        Ok(input)
    }
}

pub struct ProjectInput {
    pub version: Option<i32>,
    pub state: Option<String>,
    pub customer_id: Option<i64>,
    pub name: Option<String>,
    pub description: Option<Option<String>>,
    pub budget_minor: Option<i64>,
}

impl ProjectInput {
    pub fn read(value: Value, create: bool) -> Result<Self> {
        let mut fields = Fields::new(value)?;
        let mut input = Self {
            version: None,
            state: None,
            customer_id: None,
            name: fields.field("name", create, |v| wire::name(v, 160)),
            description: fields.optional("description", |v| {
                wire::nullable(v, |v| wire::multiline(v, 4000))
            }),
            budget_minor: fields.field("budgetMinor", create, |v| {
                minor_amount(v, 1_000_000_000_000)
            }),
        };
        if create {
            input.customer_id = fields.required("customerId", wire::record_id);
        } else {
            input.version = fields.required("version", wire::version);
            input.state = fields.optional("state", archive_state);
        }
        fields.finish()?;
        let details =
            input.name.is_some() || input.description.is_some() || input.budget_minor.is_some();
        if !create && details == input.state.is_some() {
            return Err(combination());
        }
        Ok(input)
    }
}

pub struct OrderInput {
    pub version: Option<i32>,
    pub project_id: Option<i64>,
    pub owner_id: Option<i64>,
    pub title: Option<String>,
    pub description: Option<Option<String>>,
    pub priority: Option<String>,
    pub due_date: Option<Option<NaiveDate>>,
}

impl OrderInput {
    pub fn read(value: Value, create: bool) -> Result<Self> {
        let mut fields = Fields::new(value)?;
        let mut input = Self {
            version: None,
            project_id: None,
            owner_id: fields.field("ownerId", create, wire::record_id),
            title: fields.field("title", create, |v| wire::name(v, 160)),
            description: fields.optional("description", |v| {
                wire::nullable(v, |v| wire::multiline(v, 4000))
            }),
            priority: fields.optional("priority", |v| wire::choice(v, PRIORITIES)),
            due_date: fields.optional("dueDate", |v| wire::nullable(v, calendar_date)),
        };
        if create {
            input.project_id = fields.required("projectId", wire::record_id);
        } else {
            input.version = fields.required("version", wire::version);
        }
        fields.finish()?;
        if !create
            && input.owner_id.is_none()
            && input.title.is_none()
            && input.description.is_none()
            && input.priority.is_none()
            && input.due_date.is_none()
        {
            return Err(combination());
        }
        Ok(input)
    }
}

pub struct TaskInput {
    pub version: Option<i32>,
    pub title: Option<String>,
    pub description: Option<Option<String>>,
    pub position: Option<i32>,
    pub estimated_minutes: Option<i32>,
    pub hourly_rate_minor: Option<i64>,
    pub assignee_id: Option<Option<i64>>,
    pub scheduled_start: Option<Option<Instant>>,
    pub scheduled_end: Option<Option<Instant>>,
}

impl TaskInput {
    pub fn read(value: Value, current: Option<&task::Model>) -> Result<Self> {
        let create = current.is_none();
        let mut fields = Fields::new(value)?;
        let input = Self {
            version: if create {
                None
            } else {
                fields.required("version", wire::version)
            },
            title: fields.field("title", create, |v| wire::name(v, 160)),
            description: fields.optional("description", |v| {
                wire::nullable(v, |v| wire::multiline(v, 4000))
            }),
            position: fields.field("position", create, |v| {
                wire::bounded_integer(v, 1, 1_000_000)
            }),
            estimated_minutes: fields.field("estimatedMinutes", create, minutes),
            hourly_rate_minor: fields.field("hourlyRateMinor", create, |v| {
                minor_amount(v, 1_000_000_000)
            }),
            assignee_id: fields.optional("assigneeId", |v| wire::nullable(v, wire::record_id)),
            scheduled_start: fields
                .optional("scheduledStart", |v| wire::nullable(v, input_instant)),
            scheduled_end: fields.optional("scheduledEnd", |v| wire::nullable(v, input_instant)),
        };
        fields.finish()?;
        let assignment = input.assignment(current);
        if (!create
            && !input.edits_details()
            && input.assignee_id.is_none()
            && input.scheduled_start.is_none())
            || input.scheduled_start.is_some() != input.scheduled_end.is_some()
            || !assignment.valid()
        {
            return Err(combination());
        }
        Ok(input)
    }

    pub fn edits_details(&self) -> bool {
        self.title.is_some()
            || self.description.is_some()
            || self.position.is_some()
            || self.estimated_minutes.is_some()
            || self.hourly_rate_minor.is_some()
    }

    pub fn assignment(&self, current: Option<&task::Model>) -> Assignment {
        Assignment {
            assignee: self
                .assignee_id
                .unwrap_or_else(|| current.and_then(|task| task.assignee_membership_id)),
            start: self
                .scheduled_start
                .unwrap_or_else(|| current.and_then(|task| task.scheduled_start)),
            end: self
                .scheduled_end
                .unwrap_or_else(|| current.and_then(|task| task.scheduled_end)),
        }
    }
}

#[derive(PartialEq, Eq)]
pub struct Assignment {
    pub assignee: Option<i64>,
    pub start: Option<Instant>,
    pub end: Option<Instant>,
}

impl Assignment {
    fn valid(&self) -> bool {
        match (self.start, self.end) {
            (None, None) => true,
            (Some(start), Some(end)) => self.assignee.is_some() && start < end,
            _ => false,
        }
    }
}

impl From<&task::Model> for Assignment {
    fn from(task: &task::Model) -> Self {
        Self {
            assignee: task.assignee_membership_id,
            start: task.scheduled_start,
            end: task.scheduled_end,
        }
    }
}

fn minutes(value: Value) -> Check<i32> {
    wire::bounded_integer(value, 0, 525_600)
}

pub struct TransitionInput {
    pub version: i32,
    pub action: String,
    pub reason: Option<String>,
    pub actual_minutes: Option<i32>,
    pub task_ids: Vec<i64>,
}

impl TransitionInput {
    pub fn read(value: Value, valid_actions: &[&str]) -> Result<Self> {
        let mut fields = Fields::new(value)?;
        let version = fields.required("version", wire::version);
        let action = fields.required("action", |v| wire::choice(v, valid_actions));
        let mut reason = None;
        let mut actual_minutes = None;
        let mut task_ids = None;
        match action.as_deref() {
            Some("block" | "cancel" | "refuse_sign_off") => {
                reason = fields.required("reason", |v| wire::multiline(v, 500));
                if action.as_deref() == Some("refuse_sign_off") {
                    task_ids = fields.ids("taskIds");
                }
            }
            Some("finish") => actual_minutes = fields.required("actualMinutes", minutes),
            _ => {}
        }
        fields.finish()?;
        Ok(Self {
            version: version.expect("validated version"),
            action: action.expect("validated action"),
            reason,
            actual_minutes,
            task_ids: task_ids.unwrap_or_default(),
        })
    }
}

fn enum_parameter(value: &str, allowed: &[&str]) -> Check<()> {
    allowed
        .contains(&value)
        .then_some(())
        .ok_or("invalid_value")
}

fn id_parameter(value: &str) -> Check<()> {
    wire::positive_id(value).map(|_| ()).ok_or("invalid_format")
}

fn search_parameter(value: &str) -> Check<()> {
    wire::name(Value::String(value.to_owned()), 100).map(|_| ())
}

fn boolean_parameter(value: &str) -> Check<()> {
    enum_parameter(value, &["true", "false"])
}

pub const CUSTOMER_FILTERS: &[(&str, QueryCheck)] = &[
    ("state", |v| {
        enum_parameter(v, &["active", "archived", "all"])
    }),
    ("q", search_parameter),
];

pub const PROJECT_FILTERS: &[(&str, QueryCheck)] = &[
    ("state", |v| {
        enum_parameter(v, &["active", "archived", "all"])
    }),
    ("customerId", id_parameter),
];

pub const ORDER_FILTERS: &[(&str, QueryCheck)] = &[
    ("q", search_parameter),
    ("projectId", id_parameter),
    ("state", |v| enum_parameter(v, ORDER_STATES)),
    ("priority", |v| enum_parameter(v, PRIORITIES)),
    ("ownerId", id_parameter),
    ("assigneeId", id_parameter),
    ("overdue", boolean_parameter),
    ("includeArchived", boolean_parameter),
];
