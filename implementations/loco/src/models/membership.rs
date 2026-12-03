use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "memberships")]
pub struct Model {
    #[sea_orm(primary_key)]
    #[sea_orm(unique_key = "organisation_record")]
    pub id: i64,
    #[sea_orm(unique_key = "organisation_record")]
    pub organisation_id: i64,
    pub user_id: Option<i64>,
    #[sea_orm(column_type = "Text")]
    pub invited_email: Option<String>,
    pub role_id: i64,
    #[sea_orm(column_type = "Text")]
    pub state: String,
    pub version: i32,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
    pub organisation: BelongsTo<super::organisation::Entity>,
    #[sea_orm(belongs_to, from = "user_id", to = "id")]
    pub user: BelongsTo<Option<super::user::Entity>>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, role_id)",
        to = "(organisation_id, id)"
    )]
    pub role: BelongsTo<super::role::Entity>,
}

impl ActiveModelBehavior for ActiveModel {}
