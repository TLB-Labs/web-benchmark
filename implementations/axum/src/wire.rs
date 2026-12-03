use std::{collections::BTreeMap, fmt, sync::LazyLock};

use axum::{
    body::to_bytes,
    extract::Request,
    http::{Uri, header},
};
use regex::Regex;
use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};
use validator::ValidateLength;

use crate::problem::{FieldError, Kind, Problem, Result};

const TIME_ZONES: &str = include_str!("../.build/time-zones.txt");
const MAX_BODY: usize = 10_065_536;

pub const PERMISSIONS: &[&str] = &[
    "update_organisation",
    "manage_memberships",
    "manage_roles",
    "manage_customers",
    "manage_projects",
    "see_all_work",
    "manage_work_orders",
    "approve_work_orders",
    "sign_off_work_orders",
    "own_work_orders",
    "be_assigned_tasks",
    "contribute",
    "see_activity_log",
    "see_reports",
];

pub async fn json(request: Request) -> Result<Value> {
    json_media(request.headers())?;
    decode_json(request).await
}

fn json_media(headers: &axum::http::HeaderMap) -> Result<()> {
    let mut types = headers.get_all(header::CONTENT_TYPE).iter();
    let media = types
        .next()
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse::<mime::Mime>().ok())
        .ok_or(Kind::UnsupportedMediaType)?;
    let mut params = media.params();
    if types.next().is_some()
        || media.type_() != mime::APPLICATION
        || media.subtype() != mime::JSON
        || media.suffix().is_some()
        || params
            .next()
            .is_some_and(|(key, value)| key != mime::CHARSET || value != mime::UTF_8)
        || params.next().is_some()
    {
        return Err(Kind::UnsupportedMediaType.into());
    }
    Ok(())
}

async fn decode_json(request: Request) -> Result<Value> {
    let bytes = to_bytes(request.into_body(), MAX_BODY)
        .await
        .map_err(|_| Kind::MalformedRequest)?;
    serde_json::from_slice::<UniqueValue>(&bytes)
        .map(|value| value.0)
        .map_err(|_| Kind::MalformedRequest.into())
}

pub async fn transition_json(
    request: Request,
    authorize: impl FnOnce(&str) -> Result<()>,
) -> Result<Value> {
    let uri = request.uri().clone();
    let media = json_media(request.headers());
    let decoded = decode_json(request).await;
    if let Some(action) = decoded
        .as_ref()
        .ok()
        .and_then(|value| value.get("action"))
        .and_then(Value::as_str)
    {
        authorize(action)?;
    }
    no_query(&uri)?;
    media?;
    decoded
}

// serde_json normally accepts duplicate object keys. Check every object before
// any field validation, including objects supplied for fields of other types.
struct UniqueValue(Value);

impl<'de> Deserialize<'de> for UniqueValue {
    fn deserialize<D: Deserializer<'de>>(input: D) -> std::result::Result<Self, D::Error> {
        struct JsonVisitor;
        impl<'de> Visitor<'de> for JsonVisitor {
            type Value = UniqueValue;

            fn expecting(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
                out.write_str("a JSON value with unique object keys")
            }

            fn visit_map<A: MapAccess<'de>>(
                self,
                mut map: A,
            ) -> std::result::Result<Self::Value, A::Error> {
                let mut object = Map::new();
                while let Some((key, UniqueValue(value))) =
                    map.next_entry::<String, UniqueValue>()?
                {
                    if object.insert(key, value).is_some() {
                        return Err(de::Error::custom("duplicate JSON key"));
                    }
                }
                Ok(UniqueValue(Value::Object(object)))
            }

            fn visit_seq<A: SeqAccess<'de>>(
                self,
                mut array: A,
            ) -> std::result::Result<Self::Value, A::Error> {
                let mut values = Vec::new();
                while let Some(UniqueValue(value)) = array.next_element()? {
                    values.push(value);
                }
                Ok(UniqueValue(Value::Array(values)))
            }

            fn visit_bool<E: de::Error>(self, value: bool) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }
            fn visit_i64<E: de::Error>(self, value: i64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }
            fn visit_u64<E: de::Error>(self, value: u64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }
            fn visit_f64<E: de::Error>(self, value: f64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }
            fn visit_str<E: de::Error>(self, value: &str) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }
            fn visit_unit<E: de::Error>(self) -> std::result::Result<Self::Value, E> {
                Ok(UniqueValue(Value::Null))
            }
        }
        input.deserialize_any(JsonVisitor)
    }
}

pub struct Fields {
    path: String,
    values: Map<String, Value>,
    errors: Vec<FieldError>,
}

pub type Check<T> = std::result::Result<T, &'static str>;

impl Fields {
    pub fn new(value: Value) -> Result<Self> {
        match value {
            Value::Object(values) => Ok(Self {
                path: String::new(),
                values,
                errors: vec![],
            }),
            _ => Err(Problem::body_field("", "invalid_type")),
        }
    }

    fn pointer(&self, name: &str) -> String {
        format!(
            "{}/{}",
            self.path,
            name.replace('~', "~0").replace('/', "~1")
        )
    }

    pub fn required<T>(&mut self, name: &str, check: impl FnOnce(Value) -> Check<T>) -> Option<T> {
        if !self.values.contains_key(name) {
            self.errors
                .push(FieldError::new("body", self.pointer(name), "required"));
            return None;
        }
        self.optional(name, check)
    }

    pub fn read<T>(
        &mut self,
        required: bool,
        name: &str,
        check: impl FnOnce(Value) -> Check<T>,
    ) -> Option<T> {
        if required {
            self.required(name, check)
        } else {
            self.optional(name, check)
        }
    }

    pub fn optional<T>(&mut self, name: &str, check: impl FnOnce(Value) -> Check<T>) -> Option<T> {
        match check(self.values.remove(name)?) {
            Ok(value) => Some(value),
            Err(code) => {
                self.errors
                    .push(FieldError::new("body", self.pointer(name), code));
                None
            }
        }
    }

    pub fn required_object(&mut self, name: &str) -> Option<Fields> {
        self.required(name, |value| match value {
            Value::Object(values) => Ok(Fields {
                path: String::new(),
                values,
                errors: vec![],
            }),
            _ => Err("invalid_type"),
        })
        .map(|mut fields| {
            fields.path = self.pointer(name);
            fields
        })
    }

    pub fn object(&mut self, name: &str) -> Option<Fields> {
        self.optional(name, |value| match value {
            Value::Object(values) => Ok(Fields {
                path: String::new(),
                values,
                errors: vec![],
            }),
            _ => Err("invalid_type"),
        })
        .map(|mut fields| {
            fields.path = self.pointer(name);
            fields
        })
    }

    pub fn include(&mut self, mut child: Fields) {
        child.unknown_fields();
        self.errors.extend(child.errors);
    }

    pub fn permissions(&mut self, required: bool) -> Option<Vec<String>> {
        let values = if required {
            self.required("permissions", array)
        } else {
            self.optional("permissions", array)
        }?;
        let mut selected = Vec::new();
        for (index, value) in values.into_iter().enumerate() {
            let result = choice(value, PERMISSIONS).and_then(|permission| {
                if selected.contains(&permission) {
                    Err("duplicate")
                } else {
                    Ok(permission)
                }
            });
            match result {
                Ok(permission) => selected.push(permission),
                Err(code) => self.errors.push(FieldError::new(
                    "body",
                    format!("{}/{index}", self.pointer("permissions")),
                    code,
                )),
            }
        }
        selected.sort_by_key(|name| PERMISSIONS.iter().position(|permission| name == permission));
        Some(selected)
    }

    pub fn record_ids(&mut self, name: &str) -> Option<Vec<i64>> {
        let values = self.required(name, |value| {
            let values = array(value)?;
            if values.is_empty() {
                return Err("out_of_range");
            }
            Ok(values)
        })?;
        let mut selected = std::collections::BTreeSet::new();
        for (index, value) in values.into_iter().enumerate() {
            let result = record_id(value)
                .and_then(|id| selected.insert(id).then_some(()).ok_or("duplicate"));
            if let Err(code) = result {
                self.errors.push(FieldError::new(
                    "body",
                    format!("{}/{index}", self.pointer(name)),
                    code,
                ));
            }
        }
        Some(selected.into_iter().collect())
    }

    pub fn require_change(&mut self, names: &[&str]) {
        if !names.iter().any(|name| self.values.contains_key(*name)) {
            self.errors
                .push(FieldError::new("body", &self.path, "invalid_combination"));
        }
    }

    fn unknown_fields(&mut self) {
        for name in self.values.keys() {
            let pointer = self.pointer(name);
            self.errors
                .push(FieldError::new("body", pointer, "unknown_field"));
        }
    }

    pub fn finish(mut self) -> Result<()> {
        self.unknown_fields();
        if self.errors.is_empty() {
            return Ok(());
        }
        Err(Problem::fields(Kind::ValidationFailed, self.errors))
    }
}

pub fn string(value: Value) -> Check<String> {
    match value {
        Value::String(value) => Ok(value),
        _ => Err("invalid_type"),
    }
}

pub fn nullable<T>(
    check: impl FnOnce(Value) -> Check<T>,
) -> impl FnOnce(Value) -> Check<Option<T>> {
    |value| {
        if value.is_null() {
            Ok(None)
        } else {
            check(value).map(Some)
        }
    }
}

pub fn name(value: Value, max: u64) -> Check<String> {
    let input = string(value)?;
    let value = input.trim_matches(' ');
    if !value.validate_length(Some(1), Some(max), None) {
        return Err("out_of_range");
    }
    if value.chars().any(char::is_control) || value.chars().all(char::is_whitespace) {
        return Err("invalid_format");
    }
    Ok(value.to_owned())
}

pub fn email(value: Value) -> Check<String> {
    static EMAIL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"\A[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\z"
    ).expect("email pattern")
    });
    let input = string(value)?;
    let value = input.trim_matches(' ');
    if !value.validate_length(None, Some(254), None) {
        return Err("out_of_range");
    }
    if !EMAIL.is_match(value) || value.find('@').is_some_and(|at| at > 64) {
        return Err("invalid_format");
    }
    Ok(value.to_ascii_lowercase())
}

pub fn password(value: Value) -> Check<String> {
    let value = string(value)?;
    if !value.validate_length(Some(8), Some(64), None) || value.len() > 72 {
        return Err("out_of_range");
    }
    if value.contains('\0') {
        return Err("invalid_format");
    }
    Ok(value)
}

pub fn choice(value: Value, valid: &[&str]) -> Check<String> {
    let value = string(value)?;
    valid
        .contains(&value.as_str())
        .then_some(value)
        .ok_or("invalid_value")
}

pub fn time_zone(value: Value) -> Check<String> {
    let value = string(value)?;
    if !value.validate_length(None, Some(64), None) {
        return Err("out_of_range");
    }
    if !value.split('/').all(|segment| {
        !segment.is_empty()
            && segment
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"_+.-".contains(&byte))
    }) {
        return Err("invalid_format");
    }
    if !TIME_ZONES.lines().any(|zone| zone == value) {
        return Err("invalid_value");
    }
    Ok(value)
}

fn array(value: Value) -> Check<Vec<Value>> {
    match value {
        Value::Array(values) => Ok(values),
        _ => Err("invalid_type"),
    }
}

pub fn version(value: Value) -> Check<i32> {
    bounded_integer(value, 1, i32::MAX)
}

pub fn bounded_integer(value: Value, min: i32, max: i32) -> Check<i32> {
    let value = value.as_f64().ok_or("invalid_type")?;
    if value.fract() != 0.0 {
        return Err("invalid_type");
    }
    if !(f64::from(min)..=f64::from(max)).contains(&value) {
        return Err("out_of_range");
    }
    Ok(value as i32)
}

pub fn record_id(value: Value) -> Check<i64> {
    positive_id(&string(value)?).ok_or("invalid_format")
}

pub fn positive_id(value: &str) -> Option<i64> {
    if value.starts_with('0') || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    value.parse().ok()
}

fn decode(value: &str) -> Option<String> {
    let mut bytes = value.bytes();
    while let Some(byte) = bytes.next() {
        if byte == b'%' && !(bytes.next()?.is_ascii_hexdigit() && bytes.next()?.is_ascii_hexdigit())
        {
            return None;
        }
    }
    percent_encoding::percent_decode_str(value)
        .decode_utf8()
        .ok()
        .map(|value| value.into_owned())
}

pub fn path_id(uri: &Uri, index: usize, name: &'static str) -> Result<i64> {
    uri.path()
        .split('/')
        .nth(index)
        .and_then(decode)
        .and_then(|id| positive_id(&id))
        .ok_or_else(|| {
            Problem::fields(
                Kind::InvalidParameters,
                vec![FieldError::new("path", name, "invalid_format")],
            )
        })
}

pub type QueryCheck = fn(&str) -> Check<()>;

fn query(
    uri: &Uri,
    allowed: &[(&str, QueryCheck)],
    required: &[&str],
) -> Result<BTreeMap<String, String>> {
    read_query(uri, allowed, required, false)
}

pub fn required_query(
    uri: &Uri,
    fields: &[(&str, QueryCheck)],
    required: &[&str],
) -> Result<BTreeMap<String, String>> {
    read_query(uri, fields, required, true)
}

fn read_query(
    uri: &Uri,
    allowed: &[(&str, QueryCheck)],
    required: &[&str],
    ignore_other: bool,
) -> Result<BTreeMap<String, String>> {
    let mut values = BTreeMap::new();
    let mut errors = Vec::new();
    if let Some(raw) = uri.query().filter(|raw| !raw.is_empty()) {
        for part in raw.split('&') {
            let (key, value) = part.split_once('=').unwrap_or((part, ""));
            let key = decode(key).ok_or(Kind::MalformedRequest)?;
            if ignore_other && !allowed.iter().any(|(name, _)| *name == key) {
                continue;
            }
            let value = decode(&value.replace('+', " ")).ok_or(Kind::MalformedRequest)?;
            let result = if values.contains_key(&key) {
                Err("duplicate")
            } else if let Some((_, check)) = allowed.iter().find(|(name, _)| *name == key) {
                check(&value)
            } else {
                Err("unknown_field")
            };
            if let Err(code) = result {
                errors.push(FieldError::new("query", &key, code));
            }
            values.insert(key, value);
        }
    }
    for name in required {
        if !values.contains_key(*name) {
            errors.push(FieldError::new("query", *name, "required"));
        }
    }
    if errors.is_empty() {
        return Ok(values);
    }
    Err(Problem::fields(Kind::InvalidParameters, errors))
}

fn integer(value: &str, min: i32, max: i32) -> Check<()> {
    if value.is_empty()
        || (value.len() > 1 && value.starts_with('0'))
        || !value.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err("invalid_format");
    }
    if !value.parse::<i32>().is_ok_and(|n| (min..=max).contains(&n)) {
        return Err("out_of_range");
    }
    Ok(())
}

pub fn no_query(uri: &Uri) -> Result<()> {
    query(uri, &[], &[]).map(|_| ())
}

pub fn delete_version(uri: &Uri) -> Result<i32> {
    let values = query(
        uri,
        &[("version", |value| integer(value, 1, i32::MAX))],
        &["version"],
    )?;
    Ok(values["version"].parse().expect("validated version"))
}

#[derive(serde::Serialize)]
pub struct Page<T> {
    items: Vec<T>,
    offset: i32,
    limit: i32,
    total: i64,
}

impl<T> Page<T> {
    pub fn map<U>(self, map: impl FnMut(T) -> U) -> Page<U> {
        Page {
            items: self.items.into_iter().map(map).collect(),
            offset: self.offset,
            limit: self.limit,
            total: self.total,
        }
    }
}

pub struct PageQuery {
    pub offset: i32,
    pub limit: i32,
    pub state: Option<String>,
}

impl PageQuery {
    pub fn read(uri: &Uri, membership_state: bool) -> Result<Self> {
        let filters: &[(&str, QueryCheck)] = if membership_state {
            &[("state", |value| match value {
                "invited" | "active" | "suspended" => Ok(()),
                _ => Err("invalid_value"),
            })]
        } else {
            &[]
        };
        Self::with_filters(uri, filters).map(|(page, _)| page)
    }

    pub fn with_filters(
        uri: &Uri,
        filters: &[(&str, QueryCheck)],
    ) -> Result<(Self, BTreeMap<String, String>)> {
        let mut allowed: Vec<(&str, QueryCheck)> = vec![
            ("offset", |value| integer(value, 0, i32::MAX)),
            ("limit", |value| integer(value, 1, 100)),
        ];
        allowed.extend_from_slice(filters);
        let mut values = query(uri, &allowed, &[])?;
        let page = Self {
            offset: values
                .get("offset")
                .map_or(0, |v| v.parse().expect("validated offset")),
            limit: values
                .get("limit")
                .map_or(25, |v| v.parse().expect("validated limit")),
            state: values.get("state").cloned(),
        };
        values.remove("offset");
        values.remove("limit");
        Ok((page, values))
    }

    pub fn page<T>(&self, items: Vec<T>, total: i64) -> Page<T> {
        Page {
            items,
            offset: self.offset,
            limit: self.limit,
            total,
        }
    }
}
