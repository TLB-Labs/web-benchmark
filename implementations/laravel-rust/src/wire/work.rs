use std::collections::HashSet;
use std::sync::LazyLock;

use laravel::Result;
use laravel::axum::{extract::Request, http::Uri};
use laravel::time::{
    SignedDuration,
    civil::{Date, DateTime},
};
use laravel::validation::Rule;
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::problem::Problem;
use crate::work::models::{ORDER_STATES, PRIORITIES};

use super::{Fields, Page, checked, has_json_media, json_object, no_query, positive_id};

const ARCHIVE_STATES: [&str; 2] = ["active", "archived"];
const PHONE: &str = r"\A\+[1-9][0-9]{1,14}\z";
const DATE: &str = r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z";
static INPUT_INSTANT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\z")
        .expect("input instant pattern")
});

impl Fields {
    fn decoded<T>(
        &mut self,
        name: &str,
        required: bool,
        parse: impl FnOnce(Value, &mut Self) -> Option<T>,
    ) -> Option<T> {
        let value = self.take(name, required)?;
        parse(value, self)
    }

    fn nullable<T>(
        &mut self,
        name: &str,
        parse: impl FnOnce(Value, &mut Self) -> Option<T>,
    ) -> Option<Option<T>> {
        self.decoded(name, false, |value, fields| match value {
            Value::Null => Some(None),
            value => parse(value, fields).map(Some),
        })
    }

    fn text_value(&mut self, name: &str, value: Value) -> Option<String> {
        match value {
            Value::String(value) => Some(value),
            _ => {
                self.error(name, "invalid_type");
                None
            }
        }
    }

    pub(super) fn normalise_multiline(
        &mut self,
        name: &str,
        value: Value,
        max: usize,
    ) -> Option<String> {
        let value = self
            .text_value(name, value)?
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        if value.is_empty() {
            self.error(name, "out_of_range");
        } else if !valid_text(&value, true) {
            self.error(name, "invalid_format");
        }
        self.rules(
            name,
            &value,
            [Rule::max_length(max).message("out_of_range")],
        );
        Some(value)
    }

    fn multiline(&mut self, name: &str, max: usize) -> Option<Option<String>> {
        self.nullable(name, |value, fields| {
            fields.normalise_multiline(name, value, max)
        })
    }

    pub(super) fn id_value(&mut self, name: &str, value: Value) -> Option<i64> {
        let value = self.text_value(name, value)?;
        let id = positive_id(&value);
        if id.is_none() {
            self.error(name, "invalid_format");
        }
        id
    }

    fn id(&mut self, name: &str, required: bool) -> Option<i64> {
        self.decoded(name, required, |value, fields| fields.id_value(name, value))
    }

    fn amount(&mut self, name: &str, required: bool, max: i64) -> Option<i64> {
        let value = self.string(name, required)?;
        if value.is_empty()
            || (value.len() > 1 && value.starts_with('0'))
            || !value.bytes().all(|b| b.is_ascii_digit())
        {
            self.error(name, "invalid_format");
            return None;
        }
        match value.parse::<i64>() {
            Ok(amount) => {
                self.number_rules(name, amount, 0, max);
                Some(amount)
            }
            Err(_) => {
                self.error(name, "out_of_range");
                None
            }
        }
    }

    fn integer(&mut self, name: &str, required: bool, min: i32, max: i32) -> Option<i32> {
        let value = self.take(name, required)?;
        match value {
            Value::Number(number)
                if number.is_i64()
                    || number.is_u64()
                    || number
                        .to_string()
                        .bytes()
                        .all(|b| b.is_ascii_digit() || b == b'-') =>
            {
                if let Some(value) = number.as_i64().and_then(|value| i32::try_from(value).ok()) {
                    self.number_rules(name, value.into(), min.into(), max.into());
                    Some(value)
                } else {
                    self.error(name, "out_of_range");
                    None
                }
            }
            _ => {
                self.error(name, "invalid_type");
                None
            }
        }
    }

    fn number_rules(&mut self, name: &str, value: i64, min: i64, max: i64) {
        self.normalised.insert(name.to_owned(), json!(value));
        self.rules = std::mem::take(&mut self.rules)
            .field(name, [Rule::between(min, max).message("out_of_range")]);
    }

    fn date(&mut self, name: &str) -> Option<Option<Date>> {
        self.nullable(name, |value, fields| {
            let value = fields.text_value(name, value)?;
            match calendar_date(&value) {
                Some(date) => Some(date),
                None => {
                    fields.error(name, "invalid_format");
                    None
                }
            }
        })
    }

    fn instant(&mut self, name: &str) -> Option<Option<DateTime>> {
        self.nullable(name, |value, fields| {
            let value = fields.text_value(name, value)?;
            match schedule_instant(&value) {
                Ok(instant) => Some(instant),
                Err(code) => {
                    fields.error(name, code);
                    None
                }
            }
        })
    }

    fn task_ids(&mut self) -> Vec<i64> {
        let Some(input) = self.take("taskIds", true) else {
            return Vec::new();
        };
        let Value::Array(items) = input else {
            self.error("taskIds", "invalid_type");
            return Vec::new();
        };
        if items.is_empty() {
            self.error("taskIds", "out_of_range");
        }
        let mut seen = HashSet::new();
        let mut ids = Vec::new();
        for (index, value) in items.into_iter().enumerate() {
            let field = format!("taskIds/{index}");
            if let Some(id) = self.id_value(&field, value) {
                if seen.insert(id) {
                    ids.push(id);
                } else {
                    self.error(&field, "duplicate");
                }
            }
        }
        ids
    }
}

// Laravel's Timestamp cannot represent the last day of year 9999. Store the
// UTC civil value through the ORM's DateTime mapping on the UTC connection.
fn schedule_instant(value: &str) -> std::result::Result<DateTime, &'static str> {
    if !INPUT_INSTANT.is_match(value) || value.starts_with("0000") || value.ends_with("-00:00") {
        return Err("invalid_format");
    }
    let (local, offset) = match value.strip_suffix('Z') {
        Some(local) => (local, 0),
        None => {
            let (local, offset) = value.split_at(value.len() - 6);
            let hours: i64 = offset[1..3].parse().expect("validated offset hours");
            let minutes: i64 = offset[4..6].parse().expect("validated offset minutes");
            let direction = if offset.starts_with('+') { 1 } else { -1 };
            (local, direction * (hours * 60 + minutes))
        }
    };
    let local: DateTime = local.parse().map_err(|_| "invalid_format")?;
    local
        .checked_sub(SignedDuration::from_mins(offset))
        .ok()
        .filter(|utc| utc.year() >= 1)
        .ok_or("out_of_range")
}

pub(super) fn calendar_date(value: &str) -> Option<Date> {
    static PATTERN: LazyLock<Regex> = LazyLock::new(|| Regex::new(DATE).unwrap());
    if PATTERN.is_match(value) && !value.starts_with("0000") {
        value.parse().ok()
    } else {
        None
    }
}

fn valid_text(value: &str, multiline: bool) -> bool {
    !value.chars().all(char::is_whitespace)
        && !value
            .chars()
            .any(|c| c.is_control() && !(multiline && matches!(c, '\t' | '\n')))
}

async fn edit_fields(
    request: Request,
    mutable: &[&str],
    extra: &[&str],
    patch: bool,
) -> Result<Fields> {
    no_query(request.uri())?;
    let mut allowed = mutable.to_vec();
    allowed.extend(extra);
    let input = super::json(request).await?;
    let mut fields = Fields::new(input, "", &allowed);
    if patch {
        fields.patch(mutable);
    }
    Ok(fields)
}

pub struct CustomerInput {
    pub version: Option<i32>,
    pub name: Option<String>,
    pub contact_name: Option<Option<String>>,
    pub email: Option<Option<String>>,
    pub phone: Option<Option<String>>,
    pub postal_address: Option<Option<String>>,
    pub notes: Option<Option<String>>,
    pub state: Option<String>,
}

impl CustomerInput {
    pub async fn read(request: Request, create: bool) -> Result<Self> {
        let mutable = [
            "name",
            "contactName",
            "email",
            "phone",
            "postalAddress",
            "notes",
        ];
        let mut allowed = mutable.to_vec();
        if !create {
            allowed.push("state");
        }
        let extra: &[&str] = if create { &[] } else { &["version"] };
        let mut fields = edit_fields(request, &allowed, extra, !create).await?;
        let version = (!create).then(|| fields.version()).flatten();
        let exclusive_state = fields.input.contains_key("state")
            && mutable.iter().any(|name| fields.input.contains_key(*name));
        let state = fields.choice("state", false, &ARCHIVE_STATES);
        let name = fields.name("name", create, 160);
        let contact_name = fields.nullable("contactName", |value, fields| {
            let value = fields.text_value("contactName", value)?;
            Some(fields.name_value("contactName", value, 120))
        });
        let email = fields.nullable("email", |value, fields| {
            let value = fields.text_value("email", value)?;
            Some(fields.email_value("email", value))
        });
        let phone = fields.nullable("phone", |value, fields| {
            let value = fields.text_value("phone", value)?;
            let rule = Rule::regex(PHONE)
                .expect("phone pattern")
                .message("invalid_format");
            if value.trim().is_empty() {
                fields.error("phone", "invalid_format");
            }
            fields.rules("phone", &value, [rule]);
            Some(value)
        });
        let postal_address = fields.multiline("postalAddress", 500);
        let notes = fields.multiline("notes", 4000);
        checked(fields).await?;
        combination(!exclusive_state)?;
        Ok(Self {
            version,
            name,
            contact_name,
            email,
            phone,
            postal_address,
            notes,
            state,
        })
    }
}

pub struct ProjectInput {
    pub version: Option<i32>,
    pub customer_id: Option<i64>,
    pub name: Option<String>,
    pub budget_minor: Option<i64>,
    pub description: Option<Option<String>>,
    pub state: Option<String>,
}

impl ProjectInput {
    pub async fn read(request: Request, create: bool) -> Result<Self> {
        let mutable: &[&str] = if create {
            &["name", "budgetMinor", "description"]
        } else {
            &["name", "budgetMinor", "description", "state"]
        };
        let extra: &[&str] = if create {
            &["customerId"]
        } else {
            &["version"]
        };
        let mut fields = edit_fields(request, mutable, extra, !create).await?;
        let version = (!create).then(|| fields.version()).flatten();
        let exclusive_state = fields.input.contains_key("state") && fields.input.len() > 1;
        let customer_id = fields.id("customerId", create);
        let name = fields.name("name", create, 160);
        let budget_minor = fields.amount("budgetMinor", create, 1_000_000_000_000);
        let description = fields.multiline("description", 4000);
        let state = fields.choice("state", false, &ARCHIVE_STATES);
        checked(fields).await?;
        combination(!exclusive_state)?;
        Ok(Self {
            version,
            customer_id,
            name,
            budget_minor,
            description,
            state,
        })
    }
}

pub struct OrderInput {
    pub version: Option<i32>,
    pub project_id: Option<i64>,
    pub title: Option<String>,
    pub description: Option<Option<String>>,
    pub owner_id: Option<i64>,
    pub priority: Option<String>,
    pub due_date: Option<Option<Date>>,
}

impl OrderInput {
    pub async fn read(request: Request, create: bool) -> Result<Self> {
        let extra: &[&str] = if create { &["projectId"] } else { &["version"] };
        let mut fields = edit_fields(
            request,
            &["title", "description", "ownerId", "priority", "dueDate"],
            extra,
            !create,
        )
        .await?;
        let version = (!create).then(|| fields.version()).flatten();
        let project_id = fields.id("projectId", create);
        let title = fields.name("title", create, 160);
        let description = fields.multiline("description", 4000);
        let owner_id = fields.id("ownerId", create);
        let priority = fields.choice("priority", false, &PRIORITIES);
        let due_date = fields.date("dueDate");
        checked(fields).await?;
        Ok(Self {
            version,
            project_id,
            title,
            description,
            owner_id,
            priority,
            due_date,
        })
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
    pub scheduled_start: Option<Option<DateTime>>,
    pub scheduled_end: Option<Option<DateTime>>,
}

impl TaskInput {
    pub async fn read(request: Request, create: bool) -> Result<Self> {
        let extra: &[&str] = if create { &[] } else { &["version"] };
        let mut fields = edit_fields(
            request,
            &[
                "title",
                "description",
                "position",
                "estimatedMinutes",
                "hourlyRateMinor",
                "assigneeId",
                "scheduledStart",
                "scheduledEnd",
            ],
            extra,
            !create,
        )
        .await?;
        let version = (!create).then(|| fields.version()).flatten();
        let title = fields.name("title", create, 160);
        let description = fields.multiline("description", 4000);
        let position = fields.integer("position", create, 1, 1_000_000);
        let estimated_minutes = fields.integer("estimatedMinutes", create, 0, 525_600);
        let hourly_rate_minor = fields.amount("hourlyRateMinor", create, 1_000_000_000);
        let assignee_id = fields.nullable("assigneeId", |value, fields| {
            fields.id_value("assigneeId", value)
        });
        let scheduled_start = fields.instant("scheduledStart");
        let scheduled_end = fields.instant("scheduledEnd");
        checked(fields).await?;
        combination(scheduled_start.is_some() == scheduled_end.is_some())?;
        Ok(Self {
            version,
            title,
            description,
            position,
            estimated_minutes,
            hourly_rate_minor,
            assignee_id,
            scheduled_start,
            scheduled_end,
        })
    }

    pub fn validate_schedule(
        &self,
        assignee: Option<i64>,
        start: Option<DateTime>,
        end: Option<DateTime>,
    ) -> Result<()> {
        let assignee = self.assignee_id.unwrap_or(assignee);
        let start = self.scheduled_start.unwrap_or(start);
        let end = self.scheduled_end.unwrap_or(end);
        combination(match (start, end) {
            (None, None) => true,
            (Some(start), Some(end)) => assignee.is_some() && start < end,
            _ => false,
        })
    }

    pub fn assignment_only(&self) -> bool {
        self.title.is_none()
            && self.description.is_none()
            && self.position.is_none()
            && self.estimated_minutes.is_none()
            && self.hourly_rate_minor.is_none()
            && self.assignee_id != Some(None)
    }
}

fn combination(valid: bool) -> Result<()> {
    if valid {
        Ok(())
    } else {
        Err(Problem::Validation.field("body", "", "invalid_combination"))
    }
}

pub const ORDER_ACTIONS: [&str; 5] = [
    "approve",
    "complete",
    "sign_off",
    "refuse_sign_off",
    "cancel",
];
pub const TASK_ACTIONS: [&str; 5] = ["start", "block", "unblock", "finish", "cancel"];

pub struct TransitionBody {
    uri: Uri,
    json_media: bool,
    body: Result<Map<String, Value>>,
}

impl TransitionBody {
    pub async fn read(request: Request) -> Self {
        Self {
            uri: request.uri().clone(),
            json_media: has_json_media(&request),
            body: json_object(request).await,
        }
    }

    pub fn action(&self, choices: &[&str]) -> Option<&str> {
        self.body
            .as_ref()
            .ok()?
            .get("action")?
            .as_str()
            .filter(|value| choices.contains(value))
    }

    pub async fn validate(self, order: bool) -> Result<Transition> {
        let choices = if order { &ORDER_ACTIONS } else { &TASK_ACTIONS };
        let selected = self.action(choices);
        let reason_required = matches!(selected, Some("block" | "cancel" | "refuse_sign_off"));
        let task_ids_required = selected == Some("refuse_sign_off");
        let minutes_required = selected == Some("finish");
        let mut allowed = vec!["version", "action"];
        if reason_required {
            allowed.push("reason");
        }
        if task_ids_required {
            allowed.push("taskIds");
        }
        if minutes_required {
            allowed.push("actualMinutes");
        }
        no_query(&self.uri)?;
        Problem::MediaType.require(self.json_media)?;
        let mut fields = Fields::new(self.body?, "", &allowed);
        let version = fields.version();
        let action = fields.choice("action", true, choices);
        let reason = reason_required
            .then(|| {
                fields.decoded("reason", true, |value, fields| {
                    fields.normalise_multiline("reason", value, 500)
                })
            })
            .flatten();
        let task_ids = if task_ids_required {
            fields.task_ids()
        } else {
            Vec::new()
        };
        let actual_minutes = minutes_required
            .then(|| fields.integer("actualMinutes", true, 0, 525_600))
            .flatten();
        checked(fields).await?;
        Ok(Transition {
            version: version.unwrap(),
            action: action.unwrap(),
            reason,
            task_ids,
            actual_minutes,
        })
    }
}

pub struct Transition {
    pub version: i32,
    pub action: String,
    pub reason: Option<String>,
    pub task_ids: Vec<i64>,
    pub actual_minutes: Option<i32>,
}

fn choice(value: &str, choices: &[&str]) -> std::result::Result<(), &'static str> {
    if choices.contains(&value) {
        Ok(())
    } else {
        Err("invalid_value")
    }
}

fn filter_id(value: &str) -> std::result::Result<(), &'static str> {
    positive_id(value).map(|_| ()).ok_or("invalid_format")
}

fn search(value: &str) -> std::result::Result<(), &'static str> {
    let value = value.trim_matches(' ');
    if value.is_empty() || value.chars().count() > 100 {
        Err("out_of_range")
    } else if !valid_text(value, false) {
        Err("invalid_format")
    } else {
        Ok(())
    }
}

pub struct RecordPage {
    pub page: Page,
    pub state: String,
    pub search: Option<String>,
    pub customer_id: Option<i64>,
}

impl RecordPage {
    pub fn read(uri: &Uri, customers: bool) -> Result<Self> {
        let (page, mut fields) = Page::with_filters(uri, |name, value| match name {
            "state" => choice(value, &["active", "archived", "all"]),
            "q" if customers => search(value),
            "customerId" if !customers => filter_id(value),
            _ => Err("unknown_field"),
        })?;
        Ok(Self {
            page,
            state: fields.remove("state").unwrap_or_else(|| "active".into()),
            search: fields
                .remove("q")
                .map(|value| value.trim_matches(' ').to_owned()),
            customer_id: fields
                .get("customerId")
                .and_then(|value| positive_id(value)),
        })
    }
}

pub struct OrderPage {
    pub page: Page,
    pub project_id: Option<i64>,
    pub owner_id: Option<i64>,
    pub assignee_id: Option<i64>,
    pub state: Option<String>,
    pub priority: Option<String>,
    pub search: Option<String>,
    pub overdue: Option<bool>,
    pub include_archived: bool,
}

impl OrderPage {
    pub fn read(uri: &Uri) -> Result<Self> {
        let (page, mut fields) = Page::with_filters(uri, |name, value| match name {
            "state" => choice(value, &ORDER_STATES),
            "priority" => choice(value, &PRIORITIES),
            "q" => search(value),
            "projectId" | "ownerId" | "assigneeId" => filter_id(value),
            "overdue" | "includeArchived" => choice(value, &["true", "false"]),
            _ => Err("unknown_field"),
        })?;
        Ok(Self {
            page,
            project_id: fields.get("projectId").and_then(|value| positive_id(value)),
            owner_id: fields.get("ownerId").and_then(|value| positive_id(value)),
            assignee_id: fields
                .get("assigneeId")
                .and_then(|value| positive_id(value)),
            state: fields.remove("state"),
            priority: fields.remove("priority"),
            search: fields
                .remove("q")
                .map(|value| value.trim_matches(' ').to_owned()),
            overdue: fields.get("overdue").map(|value| value == "true"),
            include_archived: fields
                .get("includeArchived")
                .is_some_and(|value| value == "true"),
        })
    }
}
