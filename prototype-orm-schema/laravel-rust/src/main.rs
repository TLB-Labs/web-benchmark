pub mod models;

use laravel::Application;
use laravel::model::Relation;
use models::{Attachment, Comment, Task, WorkOrder};
use std::process::ExitCode;

fn application() -> laravel::foundation::ApplicationBuilder {
    Application::configure().with_migrations(laravel::db::migrations!("migrations"))
}

fn main() -> ExitCode {
    if std::env::args().nth(1).as_deref() != Some("probe") {
        return application().run();
    }
    tokio::runtime::Runtime::new()
        .expect("Tokio runtime")
        .block_on(async {
            let app = application().create();
            if let Err(error) = app.scope(probe).await {
                eprintln!("{error:?}");
                return ExitCode::FAILURE;
            }
            ExitCode::SUCCESS
        })
}

async fn probe() -> laravel::Result<()> {
    println!("Laravel Rust 0.1.4. The migration CLI has schema:dump and migrate:status, with no model-to-schema diff.");
    let org = 5000000001_i64;
    let member = 5100000001_i64;
    let order_id = 5300000001_i64;
    let instant = "2026-12-03T12:34:56.123456Z".parse().unwrap();
    let order = WorkOrder::query()
        .filter(WorkOrder::organisation_id.eq(org))
        .find_or_fail(order_id)
        .await?;
    let task = order.tasks().create()
        .organisation_id(org)
        .title("Inspect")
        .created_at(instant)
        .await?;
    let task_comment = task.comments().create()
        .organisation_id(org)
        .author_membership_id(member)
        .body("Task note")
        .await?;
    order.comments().create()
        .organisation_id(org)
        .author_membership_id(member)
        .body("Work order note")
        .await?;
    let attachment = Attachment::create()
        .organisation_id(org)
        .uploader_membership_id(member)
        .task_id(Some(task.id))
        .object_key("task-file")
        .await?;

    let loaded_task = Task::query().with(Task::work_order).find_or_fail(task.id).await?;
    assert_eq!(loaded_task.work_order.id, order.id);
    assert_eq!(loaded_task.created_at, instant);
    let loaded_comment = Comment::query().with(Comment::task).find_or_fail(task_comment.id).await?;
    assert_eq!(loaded_comment.task.as_ref().unwrap().id, task.id);
    let loaded_attachment = Attachment::query().with(Attachment::task).find_or_fail(attachment.id).await?;
    assert_eq!(loaded_attachment.task.as_ref().unwrap().id, task.id);
    let loaded = WorkOrder::query()
        .filter(WorkOrder::organisation_id.eq(org))
        .with(WorkOrder::tasks.with(Task::comments))
        .with(WorkOrder::comments)
        .find_or_fail(order.id)
        .await?;
    assert_eq!(loaded.tasks.len(), 1);
    assert_eq!(loaded.tasks[0].id, task.id);
    assert_eq!(loaded.tasks[0].comments.len(), 1);
    assert_eq!(loaded.tasks[0].comments[0].body, "Task note");
    assert_eq!(loaded.comments.len(), 1);
    assert_eq!(loaded.comments[0].body, "Work order note");
    println!("PASS association writes and reads, nested with, task ID {}", task.id);
    Ok(())
}
