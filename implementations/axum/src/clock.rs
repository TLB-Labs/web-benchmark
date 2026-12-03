use std::env;

use chrono::{DateTime, Utc};

pub fn business_now() -> Result<DateTime<Utc>, &'static str> {
    env::var("WB_BUSINESS_NOW")
        .map_err(|_| "WB_BUSINESS_NOW is required")?
        .parse()
        .map_err(|_| "WB_BUSINESS_NOW must be an RFC 3339 instant")
}
