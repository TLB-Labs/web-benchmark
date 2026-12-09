<?php

namespace App\Actions;

use App\Http\Resources\RecordResource;
use App\Jobs\DeleteStoredFile;
use App\Models\ActivityRecord;
use App\Models\Attachment;
use App\Models\Comment;
use App\Models\Contribution;
use App\Models\Membership;
use App\Models\Project;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\Problem;
use App\Support\ProjectRollups;
use App\Support\WorkParent;
use Carbon\CarbonImmutable;
use DateTimeInterface;
use Illuminate\Database\Eloquent\Collection;

/** Writes and activity records belonging to one work command. */
final class WorkChanges
{
    public readonly CarbonImmutable $now;
    private readonly NotificationBatch $notifications;

    public function __construct(private readonly Membership $actor)
    {
        $this->now = CarbonImmutable::now('UTC');
        $this->notifications = new NotificationBatch;
    }

    public function notify(
        string $event, WorkOrder|Task|Comment $record, WorkOrder $order, ?Task $task, iterable $recipients,
    ): void {
        $this->notifications->add($event, $record, $order, $task, $recipients);
    }

    public function dispatchNotifications(): void
    {
        $this->notifications->dispatch($this->actor, $this->now);
    }

    public function checkVersion(WorkOrder|Task|Comment $record, int $version): void
    {
        if ($record->version !== $version) {
            throw new Problem('stale_version');
        }
    }

    public function lockProject(string $id): Project
    {
        $project = Project::query()->where('organisation_id', $this->actor->organisation_id)
            ->lock('for no key update')->findOrFail($id);
        $project->setRelation('customer', $project->customer()->sharedLock()->firstOrFail(['id', 'state']));
        if ($project->state === 'archived' || $project->customer->state === 'archived') {
            throw new Problem('lifecycle_conflict');
        }

        return $project;
    }

    public function lockMemberships(array $ids): Collection
    {
        $ids = array_values(array_unique(array_filter($ids, fn ($id) => $id !== null)));
        if ($ids === []) {
            return new Collection;
        }

        return Membership::query()->where('organisation_id', $this->actor->organisation_id)
            ->whereKey($ids)->orderBy('id')->lock('for no key update')->with('role.permissions')->get()->keyBy('id');
    }

    public function checkEligibility(Membership $membership, string $permission): void
    {
        if ($membership->state !== 'active' || ! $membership->role->grants($permission)) {
            throw new Problem('assignment_ineligible');
        }
    }

    public function checkBudget(Project $project, int $additionalValue): void
    {
        if (ProjectRollups::committed($project) + $additionalValue > (int) $project->budget_minor) {
            throw new Problem('budget_exceeded');
        }
    }

    public function fill(WorkOrder|Task $record, array $input): void
    {
        foreach (array_intersect_key($record::EDITABLE, $input) as $field => $column) {
            $record->$column = $input[$field];
        }
    }

    public function create(WorkOrder|Task $record): void
    {
        $record->organisation_id = $this->actor->organisation_id;
        $record->created_at = $record->updated_at = $this->now;
        $record->save();

        $this->recordActivity('created', $record, null, $this->values($record));
    }

    public function update(WorkOrder|Task $record, string $action = 'updated'): bool
    {
        $fields = array_intersect($record::ACTIVITY, array_keys($record->getDirty()));
        if ($fields === []) {
            return false;
        }

        $before = $this->values($record, $fields, original: true);
        $after = $this->values($record, $fields);
        $this->advance($record);
        $this->recordActivity($action, $record, $before, $after);

        return true;
    }

    public function advance(WorkOrder|Task|Comment $record): void
    {
        $record->version++;
        $record->updated_at = $this->now;
        $record->save();
    }

    public function deleteTask(Task $task): void
    {
        $before = $this->values($task);
        $task->delete();
        $this->recordActivity('deleted', $task, $before, null);
    }

    public function addContribution(Contribution $record, WorkParent $type, Project|WorkOrder|Task $parent): void
    {
        $record->organisation_id = $this->actor->organisation_id;
        $record->setAttribute($type->column(), $parent->id);
        $record->setAttribute($record->memberColumn(), $this->actor->id);
        $record->created_at = $record->updated_at = $this->now;
        $record->save();
        $this->recordContribution('created', $record, $parent, null, $record->activityValues());
    }

    public function deleteContribution(Contribution $record, Project|WorkOrder|Task $parent): void
    {
        $before = $record->activityValues();
        $record->delete();
        $this->recordContribution('deleted', $record, $parent, $before, null);
        if ($record instanceof Attachment) {
            DeleteStoredFile::dispatch($record->object_key)->afterCommit();
        }
    }

    public function recordContribution(
        string $action, Contribution $record, Project|WorkOrder|Task $parent, ?array $before, ?array $after,
    ): void {
        ActivityRecord::record(
            $this->actor, $action, $record instanceof Attachment ? 'attachment' : 'comment',
            $record, $this->now, $before, $after, [
                'parent_type' => $record->parentType()->value,
                'parent_id' => $parent->id,
                'work_order_id' => match (true) {
                    $parent instanceof Task => $parent->work_order_id,
                    $parent instanceof WorkOrder => $parent->id,
                    default => null,
                },
            ],
        );
    }

    private function recordActivity(string $action, WorkOrder|Task $record, ?array $before, ?array $after): void
    {
        $isTask = $record instanceof Task;
        ActivityRecord::record(
            $this->actor, $action, $isTask ? 'task' : 'work_order', $record, $this->now, $before, $after,
            $isTask
                ? ['parent_type' => 'work_order', 'parent_id' => $record->work_order_id, 'work_order_id' => $record->work_order_id]
                : ['parent_type' => 'project', 'parent_id' => $record->project_id, 'work_order_id' => $record->id],
        );
    }

    private function values(WorkOrder|Task $record, ?array $fields = null, bool $original = false): array
    {
        $values = [];
        foreach ($fields ?? $record::ACTIVITY as $field => $column) {
            $value = $original ? $record->getOriginal($column) : $record->$column;
            $values[$field] = $value instanceof DateTimeInterface ? RecordResource::instant($value) : $value;
        }

        return $values;
    }
}
