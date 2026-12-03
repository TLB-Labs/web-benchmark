use sea_orm::entity::prelude::*;

#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "reports")]
pub struct Model {
    #[sea_orm(primary_key)]
    pub id: i64,
    pub organisation_id: i64,
    pub requester_membership_id: i64,
    pub project_id: Option<i64>,
    pub idempotency_key: Uuid,
    pub from_date: Date,
    pub to_date: Date,
    pub time_zone: String,
    pub state: String,
    pub attempt_number: i32,
    pub object_key: Option<String>,
    pub finished_at: Option<DateTimeWithTimeZone>,
    pub failure_code: Option<String>,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
}

#[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
pub enum Relation {}

impl ActiveModelBehavior for ActiveModel {}
