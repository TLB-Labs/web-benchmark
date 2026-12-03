<?php

declare(strict_types=1);

use Illuminate\Database\Capsule\Manager;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;
use Illuminate\Database\Migrations\DatabaseMigrationRepository;
use Illuminate\Database\Migrations\Migrator;
use Illuminate\Filesystem\Filesystem;

require __DIR__.'/common.php';

abstract class Record extends Model
{
    protected $guarded = [];
    protected $dateFormat = 'Y-m-d H:i:s.uP';
}

final class Organisation extends Record {}
final class Membership extends Record {}
final class Project extends Record {}
final class WorkOrderCounter extends Record {}

final class WorkOrder extends Record
{
    public function tasks(): HasMany
    {
        return $this->hasMany(Task::class);
    }

    public function comments(): HasMany
    {
        return $this->hasMany(Comment::class);
    }
}

final class Task extends Record
{
    public function workOrder(): BelongsTo
    {
        return $this->belongsTo(WorkOrder::class);
    }

    public function comments(): HasMany
    {
        return $this->hasMany(Comment::class);
    }
}

final class Comment extends Record
{
    public function task(): BelongsTo
    {
        return $this->belongsTo(Task::class);
    }

    public function workOrder(): BelongsTo
    {
        return $this->belongsTo(WorkOrder::class);
    }
}

final class Attachment extends Record
{
    public function task(): BelongsTo
    {
        return $this->belongsTo(Task::class);
    }

    public function workOrder(): BelongsTo
    {
        return $this->belongsTo(WorkOrder::class);
    }

    public function project(): BelongsTo
    {
        return $this->belongsTo(Project::class);
    }
}

echo 'PHP '.PHP_VERSION.', Laravel '.Illuminate\Foundation\Application::VERSION."\n";
$capsule = new Manager();
$capsule->addConnection([
    'driver' => 'pgsql', 'host' => 'postgres', 'database' => getenv('PGDATABASE'),
    'username' => 'postgres', 'password' => 'prototype', 'timezone' => 'UTC',
]);
$capsule->bootEloquent();
$manager = $capsule->getDatabaseManager();
$repository = new DatabaseMigrationRepository($manager, 'migrations');
$repository->createRepository();
$migrator = new Migrator($repository, $manager, new Filesystem());
$migrator->run([__DIR__.'/eloquent-migrations']);
check($repository->getRan() === ['2026_12_03_000000_canonical'], 'migration ledger');
echo "PASS migration marker recorded. Laravel has schema inspection and schema:dump, with no model-to-schema diff.\n";

$order = WorkOrder::where('organisation_id', ORGANISATION)->findOrFail(WORK_ORDER);
$task = $order->tasks()->create(['organisation_id' => ORGANISATION, 'title' => 'Inspect', 'created_at' => INSTANT]);
$comment = $task->comments()->create(['organisation_id' => ORGANISATION, 'author_membership_id' => MEMBER, 'body' => 'Task note']);
$order->comments()->create(['organisation_id' => ORGANISATION, 'author_membership_id' => MEMBER, 'body' => 'Work order note']);
$attachment = new Attachment(['organisation_id' => ORGANISATION, 'uploader_membership_id' => MEMBER, 'object_key' => 'task-file']);
$attachment->task()->associate($task);
$attachment->save();

check(Task::with('workOrder')->findOrFail($task->id)->workOrder->id === WORK_ORDER, 'task work order');
check(Comment::with('task')->findOrFail($comment->id)->task->id === $task->id, 'comment task');
check(Attachment::with('task')->findOrFail($attachment->id)->task->id === $task->id, 'attachment task');
$order = WorkOrder::with('tasks.comments', 'comments')->where('organisation_id', ORGANISATION)->findOrFail(WORK_ORDER);
check($order->tasks->pluck('id')->all() === [$task->id], 'work order tasks');
check($order->tasks->first()->comments->pluck('body')->all() === ['Task note'], 'task comments');
check($order->comments->pluck('body')->all() === ['Work order note'], 'work order comments');
echo "PASS association writes and reads, with(tasks.comments, comments), task ID $task->id\n";
