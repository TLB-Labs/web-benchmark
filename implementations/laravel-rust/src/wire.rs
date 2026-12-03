pub mod contributions;
pub mod work;

use std::collections::{HashMap, HashSet};
use std::fmt;
use std::sync::LazyLock;

use laravel::Result;
use laravel::axum::{body::to_bytes, extract::Request, http::Uri};
use laravel::validation::{Rule, Rules, ValidationError};
use regex::Regex;
use serde::de::{self, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::{Map, Value, value::RawValue};

use crate::problem::{Field, Problem};

const JSON_LIMIT: usize = 16 * 1024 * 1024;
const TIME_ZONES: &str = include_str!("../.build/time-zones.txt");
const CURRENCIES: [&str; 5] = ["EUR", "GBP", "JPY", "KWD", "USD"];
pub const MEMBER_STATES: [&str; 3] = ["invited", "active", "suspended"];
const LINKED_STATES: [&str; 2] = ["active", "suspended"];

static EMAIL: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
    r"\A[A-Za-z0-9!#$%&'*+/=?^`{|}~_-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^`{|}~_-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\z"
).expect("email pattern")
});

pub async fn json(request: Request) -> Result<Map<String, Value>> {
    Problem::MediaType.require(has_json_media(&request))?;
    json_object(request).await
}

fn has_json_media(request: &Request) -> bool {
    let mut types = request.headers().get_all("content-type").iter();
    types
        .next()
        .and_then(|value| value.to_str().ok())
        .is_some_and(json_media)
        && types.next().is_none()
}

async fn json_object(request: Request) -> Result<Map<String, Value>> {
    let bytes = to_bytes(request.into_body(), JSON_LIMIT)
        .await
        .map_err(|_| Problem::Malformed)?;
    let raw: &RawValue = serde_json::from_slice(&bytes).map_err(|_| Problem::Malformed)?;
    match decode(raw, 0).map_err(|_| Problem::Malformed)? {
        Value::Object(object) => Ok(object),
        _ => Err(Problem::Validation.field("body", "", "invalid_type")),
    }
}

fn json_media(value: &str) -> bool {
    let mut parts = value.split(';').map(str::trim);
    if !parts
        .next()
        .is_some_and(|item| item.eq_ignore_ascii_case("application/json"))
    {
        return false;
    }
    match parts.next() {
        None => true,
        Some(parameter) => parameter.split_once('=').is_some_and(|(name, value)| {
            name.trim().eq_ignore_ascii_case("charset")
                && matches!(
                    value.trim().to_ascii_lowercase().as_str(),
                    "utf-8" | "\"utf-8\""
                )
                && parts.next().is_none()
        }),
    }
}

// Borrow raw members so the decoder sees every key before serde_json builds a map.
struct Object<'a>(Vec<(String, &'a RawValue)>);

impl<'de> Deserialize<'de> for Object<'de> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> std::result::Result<Self, D::Error> {
        struct Members;

        impl<'de> Visitor<'de> for Members {
            type Value = Object<'de>;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a JSON object")
            }

            fn visit_map<A: MapAccess<'de>>(
                self,
                mut map: A,
            ) -> std::result::Result<Self::Value, A::Error> {
                let mut seen = HashSet::new();
                let mut members = Vec::new();
                while let Some((key, value)) = map.next_entry::<String, &'de RawValue>()? {
                    if !seen.insert(key.clone()) {
                        return Err(de::Error::custom("duplicate JSON key"));
                    }
                    members.push((key, value));
                }
                Ok(Object(members))
            }
        }

        deserializer.deserialize_map(Members)
    }
}

fn decode(raw: &RawValue, depth: usize) -> std::result::Result<Value, serde_json::Error> {
    if depth >= 128 {
        return Err(de::Error::custom("JSON nesting limit exceeded"));
    }
    match raw.get().as_bytes()[0] {
        b'{' => {
            let Object(members) = serde_json::from_str(raw.get())?;
            members
                .into_iter()
                .map(|(key, value)| Ok((key, decode(value, depth + 1)?)))
                .collect()
        }
        b'[' => {
            let items: Vec<&RawValue> = serde_json::from_str(raw.get())?;
            items
                .into_iter()
                .map(|item| decode(item, depth + 1))
                .collect()
        }
        _ => serde_json::from_str(raw.get()),
    }
}

struct Fields {
    input: Map<String, Value>,
    prefix: &'static str,
    errors: Vec<Field>,
    rules: Rules,
    normalised: Map<String, Value>,
}

impl Fields {
    fn new(input: Map<String, Value>, prefix: &'static str, allowed: &[&str]) -> Self {
        let errors = input
            .keys()
            .filter(|name| !allowed.contains(&name.as_str()))
            .map(|name| {
                Field::new(
                    "body",
                    format!("{prefix}/{}", name.replace('~', "~0").replace('/', "~1")),
                    "unknown_field",
                )
            })
            .collect();
        Self {
            input,
            prefix,
            errors,
            rules: Rules::new(),
            normalised: Map::new(),
        }
    }

    fn error(&mut self, name: &str, code: &'static str) {
        self.errors
            .push(Field::new("body", format!("{}/{name}", self.prefix), code));
    }

    fn take(&mut self, name: &str, required: bool) -> Option<Value> {
        let value = self.input.remove(name);
        if value.is_none() && required {
            self.error(name, "required");
        }
        value
    }

    fn string(&mut self, name: &str, required: bool) -> Option<String> {
        match self.take(name, required)? {
            Value::String(value) => Some(value),
            _ => {
                self.error(name, "invalid_type");
                None
            }
        }
    }

    fn rules(&mut self, name: &str, value: &str, rules: impl IntoIterator<Item = Rule>) {
        self.normalised
            .insert(name.to_owned(), Value::String(value.to_owned()));
        self.rules = std::mem::take(&mut self.rules).field(name, rules);
    }

    fn name(&mut self, name: &str, required: bool, max: usize) -> Option<String> {
        let value = self.string(name, required)?;
        Some(self.name_value(name, value, max))
    }

    fn name_value(&mut self, name: &str, value: String, max: usize) -> String {
        let value = value.trim_matches(' ').to_owned();
        if value.is_empty() {
            self.error(name, "out_of_range");
        } else if value.chars().any(char::is_control) || value.chars().all(char::is_whitespace) {
            self.error(name, "invalid_format");
        }
        self.rules(
            name,
            &value,
            [Rule::max_length(max).message("out_of_range")],
        );
        value
    }

    fn email(&mut self) -> Option<String> {
        let value = self.string("email", true)?;
        Some(self.email_value("email", value))
    }

    fn email_value(&mut self, name: &str, value: String) -> String {
        let value = value.trim_matches(' ').to_ascii_lowercase();
        if value.len() > 254 {
            self.error(name, "out_of_range");
        } else if !EMAIL.is_match(&value)
            || value
                .split('@')
                .next()
                .is_some_and(|local| local.len() > 64)
        {
            self.error(name, "invalid_format");
        }
        self.rules(
            name,
            &value,
            [Rule::max_length(254).message("out_of_range")],
        );
        value
    }

    fn password(&mut self) -> Option<String> {
        let value = self.string("password", true)?;
        if value.contains('\0') {
            self.error("password", "invalid_format");
        }
        if (value.trim().is_empty() && !(8..=64).contains(&value.chars().count()))
            || value.len() > 72
        {
            self.error("password", "out_of_range");
        }
        self.rules(
            "password",
            &value,
            [
                Rule::min_length(8).message("out_of_range"),
                Rule::max_length(64).message("out_of_range"),
            ],
        );
        Some(value)
    }

    fn choice(&mut self, name: &str, required: bool, choices: &[&str]) -> Option<String> {
        let value = self.string(name, required)?;
        if value.trim().is_empty() {
            self.error(name, "invalid_value");
        }
        self.rules(
            name,
            &value,
            [Rule::one_of(choices.iter().copied()).message("invalid_value")],
        );
        Some(value)
    }

    fn time_zone(&mut self, required: bool) -> Option<String> {
        let value = self.string("timeZone", required)?;
        self.rules(
            "timeZone",
            &value,
            [Rule::max_length(64).message("out_of_range")],
        );
        let shaped = value.split('/').all(|part| {
            !part.is_empty()
                && part
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || b"_+.-".contains(&byte))
        });
        if !shaped {
            self.error("timeZone", "invalid_format");
        } else if !TIME_ZONES.lines().any(|zone| zone == value) {
            self.error("timeZone", "invalid_value");
        }
        Some(value)
    }

    fn version(&mut self) -> Option<i32> {
        match self.take("version", true)? {
            Value::Number(n)
                if n.is_i64()
                    || n.is_u64()
                    || n.to_string()
                        .bytes()
                        .all(|byte| byte.is_ascii_digit() || byte == b'-') =>
            {
                let version = n
                    .as_i64()
                    .and_then(|n| i32::try_from(n).ok())
                    .filter(|n| *n > 0);
                if version.is_none() {
                    self.error("version", "out_of_range");
                }
                version
            }
            _ => {
                self.error("version", "invalid_type");
                None
            }
        }
    }

    fn role_id(&mut self, required: bool) -> Option<i64> {
        let value = self.string("roleId", required)?;
        let parsed = positive_id(&value);
        if parsed.is_none() {
            self.error("roleId", "invalid_format");
        }
        parsed
    }

    fn permissions(&mut self, required: bool) -> Option<Vec<String>> {
        let Value::Array(items) = self.take("permissions", required)? else {
            self.error("permissions", "invalid_type");
            return None;
        };
        let mut seen = HashSet::new();
        for (index, item) in items.into_iter().enumerate() {
            let field = format!("permissions/{index}");
            match item {
                Value::String(name) if crate::directory::PERMISSIONS.contains(&name.as_str()) => {
                    if !seen.insert(name) {
                        self.error(&field, "duplicate");
                    }
                }
                Value::String(_) => self.error(&field, "invalid_value"),
                _ => self.error(&field, "invalid_type"),
            }
        }
        Some(
            crate::directory::PERMISSIONS
                .iter()
                .filter_map(|name| seen.take(*name))
                .collect(),
        )
    }

    fn patch(&mut self, keys: &[&str]) {
        if keys.iter().all(|key| !self.input.contains_key(*key)) {
            self.errors
                .push(Field::new("body", self.prefix, "invalid_combination"));
        }
    }

    async fn finish(mut self) -> Result<Vec<Field>> {
        match self.rules.validate(&self.normalised).await {
            Ok(()) => {}
            Err(ValidationError::Invalid(report)) => {
                for (name, codes) in report.errors() {
                    self.errors.extend(
                        codes.iter().map(|code| {
                            Field::new("body", format!("{}/{name}", self.prefix), code)
                        }),
                    );
                }
            }
            Err(ValidationError::Failed(error)) => return Err(error),
        }
        Ok(self.errors)
    }
}

async fn checked(fields: Fields) -> Result<()> {
    let errors = fields.finish().await?;
    if errors.is_empty() {
        Ok(())
    } else {
        Err(Problem::Validation.with_fields(errors))
    }
}

pub struct Credentials {
    pub email: String,
    pub password: String,
}

impl Credentials {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(json(request).await?, "", &["email", "password"]);
        let email = fields.email();
        let password = fields.password();
        checked(fields).await?;
        Ok(Self {
            email: email.unwrap(),
            password: password.unwrap(),
        })
    }
}

pub struct OrganisationSettings {
    pub name: String,
    pub currency: String,
    pub time_zone: String,
}

pub struct Registration {
    pub name: String,
    pub credentials: Credentials,
    pub organisation: Option<OrganisationSettings>,
}

impl Registration {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(
            json(request).await?,
            "",
            &["name", "email", "password", "organisation"],
        );
        let name = fields.name("name", true, 120);
        let email = fields.email();
        let password = fields.password();
        let mut organisation = None;
        match fields.take("organisation", false) {
            Some(Value::Object(object)) => {
                let mut settings =
                    Fields::new(object, "/organisation", &["name", "currency", "timeZone"]);
                let name = settings.name("name", true, 120);
                let currency = settings.choice("currency", true, &CURRENCIES);
                let time_zone = settings.time_zone(true);
                let errors = settings.finish().await?;
                if errors.is_empty() {
                    organisation = Some(OrganisationSettings {
                        name: name.unwrap(),
                        currency: currency.unwrap(),
                        time_zone: time_zone.unwrap(),
                    });
                }
                fields.errors.extend(errors);
            }
            Some(_) => fields.error("organisation", "invalid_type"),
            None => {}
        }
        checked(fields).await?;
        Ok(Self {
            name: name.unwrap(),
            credentials: Credentials {
                email: email.unwrap(),
                password: password.unwrap(),
            },
            organisation,
        })
    }
}

pub struct OrganisationPatch {
    pub name: Option<String>,
    pub time_zone: Option<String>,
    pub version: i32,
}

impl OrganisationPatch {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(json(request).await?, "", &["version", "name", "timeZone"]);
        fields.patch(&["name", "timeZone"]);
        let version = fields.version();
        let name = fields.name("name", false, 120);
        let time_zone = fields.time_zone(false);
        checked(fields).await?;
        Ok(Self {
            version: version.unwrap(),
            name,
            time_zone,
        })
    }
}

pub struct MembershipCreate {
    pub email: String,
    pub role_id: i64,
}

impl MembershipCreate {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(json(request).await?, "", &["email", "roleId"]);
        let email = fields.email();
        let role_id = fields.role_id(true);
        checked(fields).await?;
        Ok(Self {
            email: email.unwrap(),
            role_id: role_id.unwrap(),
        })
    }
}

pub struct MembershipPatch {
    pub role_id: Option<i64>,
    pub state: Option<String>,
    pub version: i32,
}

impl MembershipPatch {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(json(request).await?, "", &["version", "roleId", "state"]);
        fields.patch(&["roleId", "state"]);
        let version = fields.version();
        let role_id = fields.role_id(false);
        let state = fields.choice("state", false, &LINKED_STATES);
        checked(fields).await?;
        Ok(Self {
            version: version.unwrap(),
            role_id,
            state,
        })
    }
}

pub struct RoleCreate {
    pub name: String,
    pub permissions: Vec<String>,
}

impl RoleCreate {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(json(request).await?, "", &["name", "permissions"]);
        let name = fields.name("name", true, 80);
        let permissions = fields.permissions(true);
        checked(fields).await?;
        Ok(Self {
            name: name.unwrap(),
            permissions: permissions.unwrap(),
        })
    }
}

pub struct RolePatch {
    pub name: Option<String>,
    pub permissions: Option<Vec<String>>,
    pub version: i32,
}

impl RolePatch {
    pub async fn read(request: Request) -> Result<Self> {
        let mut fields = Fields::new(
            json(request).await?,
            "",
            &["version", "name", "permissions"],
        );
        fields.patch(&["name", "permissions"]);
        let version = fields.version();
        let name = fields.name("name", false, 80);
        let permissions = fields.permissions(false);
        checked(fields).await?;
        Ok(Self {
            version: version.unwrap(),
            name,
            permissions,
        })
    }
}

pub(crate) fn positive_id(value: &str) -> Option<i64> {
    if value.starts_with('0') || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    value.parse().ok()
}

pub fn path_id(uri: &Uri, index: usize, name: &'static str) -> Result<i64> {
    let segment = uri.path().split('/').nth(index).unwrap_or_default();
    decode_parameter(segment, false)
        .ok()
        .and_then(|segment| positive_id(&segment))
        .ok_or_else(|| Problem::Parameters.field("path", name, "invalid_format"))
}

fn decode_parameter(value: &str, plus_is_space: bool) -> Result<String> {
    let mut encoded = value.bytes();
    let mut decoded = Vec::with_capacity(value.len());
    while let Some(byte) = encoded.next() {
        let byte = match byte {
            b'%' => {
                let high = encoded
                    .next()
                    .and_then(|byte| char::from(byte).to_digit(16))
                    .ok_or(Problem::Malformed)?;
                let low = encoded
                    .next()
                    .and_then(|byte| char::from(byte).to_digit(16))
                    .ok_or(Problem::Malformed)?;
                (high * 16 + low) as u8
            }
            b'+' if plus_is_space => b' ',
            byte => byte,
        };
        decoded.push(byte);
    }
    String::from_utf8(decoded).map_err(|_| Problem::Malformed.into())
}

fn query(
    uri: &Uri,
    rule: impl Fn(&str, &str) -> std::result::Result<(), &'static str>,
) -> Result<HashMap<String, String>> {
    query_for(uri, None, rule)
}

fn query_for(
    uri: &Uri,
    only: Option<&[&str]>,
    rule: impl Fn(&str, &str) -> std::result::Result<(), &'static str>,
) -> Result<HashMap<String, String>> {
    let mut fields = HashMap::new();
    let mut errors = Vec::new();
    if let Some(raw) = uri.query().filter(|query| !query.is_empty()) {
        for pair in raw.split('&') {
            let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
            let name = match decode_parameter(name, false) {
                Ok(name) if only.is_none_or(|keys| keys.contains(&name.as_str())) => name,
                Ok(_) => continue,
                Err(error) if only.is_none() => return Err(error),
                Err(_) => continue,
            };
            let value = decode_parameter(value, true)?;
            let checked = if fields.contains_key(&name) {
                Err("duplicate")
            } else {
                rule(&name, &value)
            };
            if let Err(code) = checked {
                errors.push(Field::new("query", name.clone(), code));
            }
            fields.insert(name, value);
        }
    }
    if !errors.is_empty() {
        return Err(Problem::Parameters.with_fields(errors));
    }
    Ok(fields)
}

pub fn no_query(uri: &Uri) -> Result<()> {
    query(uri, |_, _| Err("unknown_field")).map(|_| ())
}

fn query_integer(value: &str, min: u32, max: u32) -> std::result::Result<(), &'static str> {
    if value.is_empty()
        || (value.len() > 1 && value.starts_with('0'))
        || !value.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err("invalid_format");
    }
    match value.parse::<u32>() {
        Ok(number) if (min..=max).contains(&number) => Ok(()),
        _ => Err("out_of_range"),
    }
}

pub fn deletion_version(uri: &Uri) -> Result<i32> {
    let fields = query(uri, |name, value| match name {
        "version" => query_integer(value, 1, i32::MAX as u32),
        _ => Err("unknown_field"),
    })?;
    fields
        .get("version")
        .map(|value| value.parse().unwrap())
        .ok_or_else(|| Problem::Parameters.field("query", "version", "required"))
}

pub struct Page {
    pub offset: u64,
    pub limit: u64,
    pub state: Option<String>,
}

impl Page {
    pub fn read(uri: &Uri, membership_state: bool) -> Result<Self> {
        let (mut page, mut fields) = Self::with_filters(uri, |name, value| match name {
            "state" if membership_state => {
                if MEMBER_STATES.contains(&value) {
                    Ok(())
                } else {
                    Err("invalid_value")
                }
            }
            _ => Err("unknown_field"),
        })?;
        page.state = fields.remove("state");
        Ok(page)
    }

    pub(crate) fn with_filters(
        uri: &Uri,
        filter: impl Fn(&str, &str) -> std::result::Result<(), &'static str>,
    ) -> Result<(Self, HashMap<String, String>)> {
        let fields = query(uri, |name, value| match name {
            "offset" => query_integer(value, 0, i32::MAX as u32),
            "limit" => query_integer(value, 1, 100),
            _ => filter(name, value),
        })?;
        let page = Self {
            offset: fields
                .get("offset")
                .map_or(0, |value| value.parse().unwrap()),
            limit: fields
                .get("limit")
                .map_or(25, |value| value.parse().unwrap()),
            state: None,
        };
        Ok((page, fields))
    }
}
