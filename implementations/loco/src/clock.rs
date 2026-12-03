use chrono::{DateTime, Utc};
use loco_rs::Error;

/// Observation time for business-local queries. Sessions and command timestamps use wall time.
pub fn business_now() -> loco_rs::Result<DateTime<Utc>> {
    std::env::var("WB_BUSINESS_NOW")
        .ok()
        .and_then(|instant| instant.parse().ok())
        .ok_or_else(|| Error::Message("WB_BUSINESS_NOW must be an RFC 3339 instant".into()))
}
