use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "activity_records")]
pub struct Model {
    #[sea_orm(primary_key)]
    pub id: i64,
    pub organisation_id: i64,
    pub actor_membership_id: i64,
    #[sea_orm(column_type = "Text")]
    pub action: String,
    #[sea_orm(column_type = "Text")]
    pub record_type: String,
    pub record_id: i64,
    #[sea_orm(column_type = "Text")]
    pub parent_type: Option<String>,
    pub parent_id: Option<i64>,
    pub work_order_id: Option<i64>,
    pub occurred_at: DateTimeWithTimeZone,
    pub before_values: Option<Json>,
    pub after_values: Option<Json>,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, actor_membership_id)",
        to = "(organisation_id, id)"
    )]
    pub actor: BelongsTo<super::membership::Entity>,
}

impl ActiveModelBehavior for ActiveModel {}
