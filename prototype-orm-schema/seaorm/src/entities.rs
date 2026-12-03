pub mod organisation {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "organisations")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub id: i64,
        #[sea_orm(column_type = "Text")]
        pub name: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod membership {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "memberships")]
    pub struct Model {
        #[sea_orm(unique_key = "org_id")]
        pub organisation_id: i64,
        #[sea_orm(primary_key)]
        #[sea_orm(unique_key = "org_id")]
        pub id: i64,
        #[sea_orm(column_type = "Text")]
        pub invited_email: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod project {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "projects")]
    pub struct Model {
        #[sea_orm(unique_key = "org_id")]
        pub organisation_id: i64,
        #[sea_orm(primary_key)]
        #[sea_orm(unique_key = "org_id")]
        pub id: i64,
        #[sea_orm(column_type = "Text")]
        pub title: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod work_order_counter {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "work_order_counters")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub id: i64,
        #[sea_orm(unique)]
        pub organisation_id: i64,
        pub last_number: i64,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod work_order {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "work_orders")]
    pub struct Model {
        #[sea_orm(unique_key = "org_id")]
        #[sea_orm(unique_key = "org_number")]
        pub organisation_id: i64,
        #[sea_orm(primary_key)]
        #[sea_orm(unique_key = "org_id")]
        pub id: i64,
        pub project_id: i64,
        pub owner_membership_id: i64,
        #[sea_orm(unique_key = "org_number")]
        pub number: i64,
        #[sea_orm(column_type = "Text")]
        pub title: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, project_id)", to = "(organisation_id, id)")]
        pub project: BelongsTo<super::project::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, owner_membership_id)", to = "(organisation_id, id)")]
        pub owner_membership: BelongsTo<super::membership::Entity>,
        #[sea_orm(has_many)]
        pub tasks: HasMany<super::task::Entity>,
        #[sea_orm(has_many)]
        pub comments: HasMany<super::comment::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod task {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "tasks")]
    pub struct Model {
        #[sea_orm(unique_key = "org_id")]
        pub organisation_id: i64,
        #[sea_orm(primary_key)]
        #[sea_orm(unique_key = "org_id")]
        pub id: i64,
        pub work_order_id: i64,
        pub assignee_membership_id: Option<i64>,
        #[sea_orm(column_type = "Text")]
        pub title: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, work_order_id)", to = "(organisation_id, id)")]
        pub work_order: BelongsTo<super::work_order::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, assignee_membership_id)", to = "(organisation_id, id)")]
        pub assignee_membership: BelongsTo<Option<super::membership::Entity>>,
        #[sea_orm(has_many)]
        pub comments: HasMany<super::comment::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod comment {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "comments")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub id: i64,
        pub organisation_id: i64,
        pub work_order_id: Option<i64>,
        pub task_id: Option<i64>,
        pub author_membership_id: i64,
        #[sea_orm(column_type = "Text")]
        pub body: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, work_order_id)", to = "(organisation_id, id)")]
        pub work_order: BelongsTo<Option<super::work_order::Entity>>,
        #[sea_orm(belongs_to, from = "(organisation_id, task_id)", to = "(organisation_id, id)")]
        pub task: BelongsTo<Option<super::task::Entity>>,
        #[sea_orm(belongs_to, from = "(organisation_id, author_membership_id)", to = "(organisation_id, id)")]
        pub author_membership: BelongsTo<super::membership::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod attachment {
    use sea_orm::entity::prelude::*;

    #[sea_orm::model]
    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "attachments")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub id: i64,
        pub organisation_id: i64,
        pub project_id: Option<i64>,
        pub work_order_id: Option<i64>,
        pub task_id: Option<i64>,
        pub uploader_membership_id: i64,
        #[sea_orm(unique)]
        #[sea_orm(column_type = "Text")]
        pub object_key: String,
        pub created_at: DateTimeWithTimeZone,
        pub updated_at: DateTimeWithTimeZone,
        #[sea_orm(belongs_to, from = "organisation_id", to = "id")]
        pub organisation: BelongsTo<super::organisation::Entity>,
        #[sea_orm(belongs_to, from = "(organisation_id, project_id)", to = "(organisation_id, id)")]
        pub project: BelongsTo<Option<super::project::Entity>>,
        #[sea_orm(belongs_to, from = "(organisation_id, work_order_id)", to = "(organisation_id, id)")]
        pub work_order: BelongsTo<Option<super::work_order::Entity>>,
        #[sea_orm(belongs_to, from = "(organisation_id, task_id)", to = "(organisation_id, id)")]
        pub task: BelongsTo<Option<super::task::Entity>>,
        #[sea_orm(belongs_to, from = "(organisation_id, uploader_membership_id)", to = "(organisation_id, id)")]
        pub uploader_membership: BelongsTo<super::membership::Entity>,
    }

    impl ActiveModelBehavior for ActiveModel {}
}
