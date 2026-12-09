<?php

namespace App\Actions;

use App\Models\Membership;
use App\Models\Project;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\Problem;
use Illuminate\Database\Eloquent\Collection;
use Illuminate\Support\Facades\DB;

final class ManageWorkOrders
{
    public function create(Membership $actor, array $input): WorkOrder
    {
        $project = Project::query()->visibleTo($actor)->findOrFail($input['projectId']);
        $owner = Membership::query()->where('organisation_id', $actor->organisation_id)->findOrFail($input['ownerId']);

        $changes = new WorkChanges($actor);
        $changes->lockProject((string) $project->id);
        if (! $actor->role->grants('see_all_work')) {
            Project::query()->visibleTo($actor)->whereKey($project->id)->firstOrFail(['id']);
        }
        $memberships = $changes->lockMemberships([$owner->id]);
        $changes->checkEligibility($memberships[$owner->id], 'own_work_orders');

        $order = new WorkOrder;
        $order->project_id = $project->id;
        $order->number = DB::selectOne(
            'UPDATE work_order_counters SET last_number = last_number + 1, updated_at = ?
             WHERE organisation_id = ? RETURNING last_number',
            [$changes->now->format('Y-m-d H:i:s.uP'), $actor->organisation_id],
        )->last_number;
        $changes->fill($order, $input);
        $changes->create($order);

        return $order;
    }

    public function update(Membership $actor, WorkOrder $order, array $input): void
    {
        if (isset($input['ownerId'])) {
            Membership::query()->where('organisation_id', $actor->organisation_id)->findOrFail($input['ownerId']);
        }

        $changes = new WorkChanges($actor);
        $changes->checkVersion($order, $input['version']);
        $changes->lockProject($order->project_id);
        if (! in_array($order->state, WorkOrder::OPEN_STATES, true)) {
            throw new Problem('lifecycle_conflict');
        }

        $previousOwner = $order->owner_membership_id;
        $changes->fill($order, $input);
        if ($order->isDirty('owner_membership_id')) {
            $memberships = $changes->lockMemberships([$previousOwner, $order->owner_membership_id]);
            $changes->checkEligibility($memberships[$order->owner_membership_id], 'own_work_orders');
            $changes->notify('work_order_owner_changed', $order, $order, null, [$order->owner_membership_id]);
        }
        $changes->update($order);
        $changes->dispatchNotifications();
    }

    public function transition(Membership $actor, WorkOrder $order, array $input): void
    {
        $selected = new Collection;
        if ($input['action'] === 'refuse_sign_off') {
            $selected = Task::query()->visibleTo($actor)->whereKey($input['taskIds'])->get();
            if ($selected->count() !== count($input['taskIds'])) {
                throw new Problem('not_found');
            }
        }

        $changes = new WorkChanges($actor);
        $changes->checkVersion($order, $input['version']);
        $project = $changes->lockProject($order->project_id);

        $action = match ($input['action']) {
            'approve' => $this->approve($changes, $project, $order),
            'complete' => $this->complete($changes, $order),
            'sign_off' => $this->signOff($changes, $order),
            'refuse_sign_off' => $this->refuse($changes, $order, $selected, $input['reason']),
            'cancel' => $this->cancel($changes, $order, $input['reason']),
        };
        $changes->update($order, $action);
        $changes->dispatchNotifications();
    }

    private function approve(WorkChanges $changes, Project $project, WorkOrder $order): string
    {
        if ($order->state !== 'draft') {
            throw new Problem('lifecycle_conflict');
        }

        $value = (int) $order->tasks()->where('organisation_id', $order->organisation_id)
            ->where('state', '<>', 'cancelled')
            ->selectRaw('COALESCE(SUM('.Task::ESTIMATED_VALUE.'), 0) AS value')->firstOrFail()->value;
        if ($value <= 0) {
            throw new Problem('lifecycle_conflict');
        }
        $changes->checkBudget($project, $value);
        $order->state = 'approved';
        $order->approved_at ??= $changes->now;

        $changes->notify('work_order_approved', $order, $order, null, [$order->owner_membership_id]);

        return 'approved';
    }

    private function complete(WorkChanges $changes, WorkOrder $order): string
    {
        $tasks = $order->tasks()->where('organisation_id', $order->organisation_id);
        if ($order->state !== 'in_progress'
            || (clone $tasks)->whereIn('state', Task::UNFINISHED)->exists()
            || ! $tasks->where('state', 'done')->exists()) {
            throw new Problem('lifecycle_conflict');
        }
        $order->state = 'completed';

        $recipients = Membership::query()->where('organisation_id', $order->organisation_id)
            ->where('state', 'active')
            ->whereHas('role.permissions', fn ($query) => $query->where('name', 'see_all_work'))
            ->whereHas('role.permissions', fn ($query) => $query->where('name', 'sign_off_work_orders'))
            ->pluck('id');
        $changes->notify('work_order_completed', $order, $order, null, $recipients);

        return 'completed';
    }

    private function signOff(WorkChanges $changes, WorkOrder $order): string
    {
        if ($order->state !== 'completed') {
            throw new Problem('lifecycle_conflict');
        }
        $order->state = 'closed';
        $order->closed_at = $changes->now;

        $changes->notify('work_order_signed_off', $order, $order, null, [$order->owner_membership_id]);

        return 'signed_off';
    }

    private function refuse(WorkChanges $changes, WorkOrder $order, Collection $selected, string $reason): string
    {
        if ($order->state !== 'completed' || $selected->contains(
            fn (Task $task) => $task->work_order_id !== (string) $order->id || $task->state !== 'done',
        )) {
            throw new Problem('lifecycle_conflict');
        }

        $changes->lockMemberships($selected->pluck('assignee_membership_id')->all());
        foreach ($selected as $task) {
            $task->state = 'in_progress';
            $task->scheduled_start = $task->scheduled_end = $task->actual_minutes = null;
            $task->last_reason = $reason;
            $changes->update($task, 'reopened');
            $changes->notify('task_reopened', $task, $order, $task, [$task->assignee_membership_id]);
        }
        $order->state = 'in_progress';
        $order->last_reason = $reason;

        $changes->notify('work_order_sign_off_refused', $order, $order, null, [$order->owner_membership_id]);

        return 'refused_sign_off';
    }

    private function cancel(WorkChanges $changes, WorkOrder $order, string $reason): string
    {
        if (! in_array($order->state, WorkOrder::OPEN_STATES, true)) {
            throw new Problem('lifecycle_conflict');
        }

        $unfinished = $order->tasks()->where('organisation_id', $order->organisation_id)
            ->whereIn('state', Task::UNFINISHED)->get();
        $changes->lockMemberships($unfinished->pluck('assignee_membership_id')->all());
        foreach ($unfinished as $task) {
            $task->state = 'cancelled';
            $task->last_reason = $reason;
            $changes->update($task, 'cancelled');
        }
        $order->state = 'cancelled';
        $order->last_reason = $reason;

        $changes->notify(
            'work_order_cancelled', $order, $order, null,
            $unfinished->pluck('assignee_membership_id')->push($order->owner_membership_id),
        );

        return 'cancelled';
    }
}
