use laravel::time::{Dates, Timestamp, civil::DateTime};
use std::env;

pub fn command_time() -> Timestamp {
    Timestamp::now()
}

// Work read models use this observation time when they calculate overdue status.
pub fn business_now() -> Timestamp {
    env::var("WB_BUSINESS_NOW").map_or_else(
        |_| command_time(),
        |value| value.parse().expect("WB_BUSINESS_NOW must be an instant"),
    )
}

pub fn instant(value: Timestamp) -> String {
    value.format("%Y-%m-%dT%H:%M:%S%.3fZ")
}

pub fn schedule_instant(value: DateTime) -> String {
    value.strftime("%Y-%m-%dT%H:%M:%S%.3fZ").to_string()
}
