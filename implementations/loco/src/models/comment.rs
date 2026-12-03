use sea_orm::entity::prelude::*;

#[sea_orm::model]
#[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
#[sea_orm(table_name = "comments")]
pub struct Model {
    #[sea_orm(primary_key)]
    pub id: i64,
    pub organisation_id: i64,
    pub author_membership_id: i64,
    pub work_order_id: Option<i64>,
    pub task_id: Option<i64>,
    #[sea_orm(column_type = "Text")]
    pub body: String,
    pub version: i32,
    pub created_at: DateTimeWithTimeZone,
    pub updated_at: DateTimeWithTimeZone,
    #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
    pub organisation: BelongsTo<super::organisation::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, author_membership_id)",
        to = "(organisation_id, id)"
    )]
    pub author: BelongsTo<super::membership::Entity>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, work_order_id)",
        to = "(organisation_id, id)"
    )]
    pub work_order: BelongsTo<Option<super::work_order::Entity>>,
    #[sea_orm(
        belongs_to,
        from = "(organisation_id, task_id)",
        to = "(organisation_id, id)"
    )]
    pub task: BelongsTo<Option<super::task::Entity>>,
}

impl ActiveModelBehavior for ActiveModel {}
