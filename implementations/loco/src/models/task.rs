use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "tasks")]
pub struct Model {
    #[sea_orm(primary_key)]
    #[sea_orm(unique_key = "organisation_record")]
    pub id: i64,
    #[sea_orm(unique_key = "organisation_record")]
    pub organisation_id: i64,
    pub work_order_id: i64,
    pub assignee_membership_id: Option<i64>,
    #[sea_orm(column_type = "Text")]
    pub title: String,
    #[sea_orm(column_type = "Text")]
    pub description: Option<String>,
    pub position: i32,
    pub estimated_minutes: i32,
    pub actual_minutes: Option<i32>,
    pub hourly_rate_minor: i64,
    pub scheduled_start: Option<DateTimeWithTimeZone>,
    pub scheduled_end: Option<DateTimeWithTimeZone>,
    #[sea_orm(column_type = "Text")]
    pub state: String,
    #[sea_orm(column_type = "Text")]
    pub last_reason: Option<String>,
    pub version: i32,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
    pub organisation: BelongsTo<super::organisation::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, work_order_id)",
        to = "(organisation_id, id)"
    )]
    pub work_order: BelongsTo<super::work_order::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, assignee_membership_id)",
        to = "(organisation_id, id)"
    )]
    pub assignee: BelongsTo<Option<super::membership::Entity>>,
}

impl ActiveModelBehavior for ActiveModel {}
