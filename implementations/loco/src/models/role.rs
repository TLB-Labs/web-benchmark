use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "roles")]
pub struct Model {
    #[sea_orm(primary_key)]
    #[sea_orm(unique_key = "organisation_record")]
    pub id: i64,
    #[sea_orm(unique_key = "organisation_record")]
    pub organisation_id: i64,
    #[sea_orm(column_type = "Text")]
    pub name: String,
    pub is_administrator: bool,
    pub ever_held: bool,
    pub version: i32,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
    pub organisation: BelongsTo<super::organisation::Entity>,
}

impl ActiveModelBehavior for ActiveModel {}
