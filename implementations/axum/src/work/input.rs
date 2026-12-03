use std::sync::LazyLock;

use chrono::{DateTime, Datelike, NaiveDate, Utc};
use regex::Regex;
use serde_json::Value;
use validator::ValidateLength;

use crate::{
    problem::{Problem, Result},
    wire::{self, Check},
};

pub const ARCHIVE_STATES: &[&str] = &["active", "archived"];
pub const ORDER_STATES: &[&str] = &[
    "draft",
    "approved",
    "in_progress",
    "completed",
    "closed",
    "cancelled",
];
pub const PRIORITIES: &[&str] = &["low", "normal", "high", "urgent"];

pub fn name(value: Value) -> Check<String> {
    wire::name(value, 160)
}

pub fn multiline(value: Value, max: u64) -> Check<String> {
    let value = wire::string(value)?
        .replace("\r\n", "\n")
        .replace('\r', "\n");
    if !value.validate_length(Some(1), Some(max), None) {
        return Err("out_of_range");
    }
    if value.chars().all(char::is_whitespace)
        || value
            .chars()
            .any(|ch| ch.is_control() && !matches!(ch, '\n' | '\t'))
    {
        return Err("invalid_format");
    }
    Ok(value)
}

pub fn description(value: Value) -> Check<String> {
    multiline(value, 4000)
}

pub fn reason(value: Value) -> Check<String> {
    multiline(value, 500)
}

pub fn phone(value: Value) -> Check<String> {
    let value = wire::string(value)?;
    let mut digits = value.strip_prefix('+').ok_or("invalid_format")?.bytes();
    if !(3..=16).contains(&value.len())
        || !digits
            .next()
            .is_some_and(|first| (b'1'..=b'9').contains(&first))
        || !digits.all(|byte| byte.is_ascii_digit())
    {
        return Err("invalid_format");
    }
    Ok(value)
}

pub fn minor(value: Value, max: i64) -> Check<i64> {
    let value = wire::string(value)?;
    let number = if value == "0" {
        0
    } else {
        if value.is_empty()
            || value.starts_with('0')
            || !value.bytes().all(|byte| byte.is_ascii_digit())
        {
            return Err("invalid_format");
        }
        value.parse().map_err(|_| "out_of_range")?
    };
    (number <= max).then_some(number).ok_or("out_of_range")
}

pub fn minutes(value: Value) -> Check<i32> {
    wire::bounded_integer(value, 0, 525_600)
}

pub fn date(value: Value) -> Check<NaiveDate> {
    let value = wire::string(value)?;
    let date = NaiveDate::parse_from_str(&value, "%Y-%m-%d").map_err(|_| "invalid_format")?;
    if date.year() < 1 || value.len() != 10 || date.to_string() != value {
        return Err("invalid_format");
    }
    Ok(date)
}

pub fn instant(value: Value) -> Check<DateTime<Utc>> {
    static INPUT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](\.[0-9]{1,3})?(Z|[+-][0-9]{2}:[0-9]{2})\z"
    ).expect("instant shape")
    });
    let value = wire::string(value)?;
    if !INPUT.is_match(&value) || value.starts_with("0000") || value.ends_with("-00:00") {
        return Err("invalid_format");
    }
    let at = DateTime::parse_from_rfc3339(&value)
        .map_err(|_| "invalid_format")?
        .to_utc();
    // Its canonical UTC representation must fit the response instant schema.
    if !(1..=9999).contains(&at.year()) {
        return Err("invalid_format");
    }
    Ok(at)
}

pub fn query_choice(value: &str, allowed: &[&str]) -> Check<()> {
    allowed
        .contains(&value)
        .then_some(())
        .ok_or("invalid_value")
}

pub fn archive_filter(value: &str) -> Check<()> {
    query_choice(value, &["active", "archived", "all"])
}

pub fn query_id(value: &str) -> Check<()> {
    wire::positive_id(value).map(|_| ()).ok_or("invalid_format")
}

pub fn query_bool(value: &str) -> Check<()> {
    query_choice(value, &["true", "false"])
}

pub fn query_search(value: &str) -> Check<()> {
    wire::name(Value::String(value.to_owned()), 100).map(|_| ())
}

pub fn combination(valid: bool) -> Result<()> {
    if valid {
        Ok(())
    } else {
        Err(Problem::body_field("", "invalid_combination"))
    }
}
