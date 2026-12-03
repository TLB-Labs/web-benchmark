use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "work_orders")]
pub struct Model {
    #[sea_orm(primary_key)]
    #[sea_orm(unique_key = "organisation_record")]
    pub id: i64,
    #[sea_orm(unique_key = "organisation_record")]
    pub organisation_id: i64,
    pub project_id: i64,
    pub owner_membership_id: i64,
    pub number: i64,
    #[sea_orm(column_type = "Text")]
    pub title: String,
    #[sea_orm(column_type = "Text")]
    pub description: Option<String>,
    #[sea_orm(column_type = "Text")]
    pub priority: String,
    pub due_date: Option<Date>,
    #[sea_orm(column_type = "Text")]
    pub state: String,
    #[sea_orm(column_type = "Text")]
    pub last_reason: Option<String>,
    pub approved_at: Option<DateTimeWithTimeZone>,
    pub closed_at: Option<DateTimeWithTimeZone>,
    pub version: i32,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
    pub organisation: BelongsTo<super::organisation::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, project_id)",
        to = "(organisation_id, id)"
    )]
    pub project: BelongsTo<super::project::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, owner_membership_id)",
        to = "(organisation_id, id)"
    )]
    pub owner: BelongsTo<super::membership::Entity>,
}

impl ActiveModelBehavior for ActiveModel {}
