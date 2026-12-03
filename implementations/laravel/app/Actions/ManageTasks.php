<?php

namespace App\Actions;

use App\Models\Attachment;
use App\Models\Comment;
use App\Models\Membership;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\Problem;

final class ManageTasks
{
    public function create(Membership $actor, WorkOrder $order, array $input): Task
    {
        $this->resolveAssignee($actor, $input);
        $changes = new WorkChanges($actor);
        $project = $changes->lockProject($order->project_id);
        $this->checkOrderIsOpen($order);

        $task = new Task;
        $task->work_order_id = $order->id;
        $changes->fill($task, $input);
        $this->checkAssignment($changes, $task);
        if ($order->approved_at !== null) {
            $changes->checkBudget($project, $task->estimatedValue());
        }
        $this->checkOverlap($actor, $task);
        $changes->create($task);
        $changes->advance($order);

        $changes->notify('task_assigned', $task, $order, $task, [$task->assignee_membership_id]);
        $changes->dispatchNotifications();

        return $task;
    }

    public function update(Membership $actor, Task $task, array $input): void
    {
        $this->resolveAssignee($actor, $input);
        $order = $task->workOrder;
        $changes = new WorkChanges($actor);
        $changes->checkVersion($task, $input['version']);
        $project = $changes->lockProject($order->project_id);
        $this->checkOrderIsOpen($order);

        if ($task->state !== 'to_do' && (
            ! in_array($task->state, ['in_progress', 'blocked'], true)
            || array_diff_key($input, Task::ASSIGNMENT, ['version' => true]) !== []
            || (array_key_exists('assigneeId', $input) && $input['assigneeId'] === null)
        )) {
            throw new Problem('lifecycle_conflict');
        }

        $previousValue = $task->estimatedValue();
        $changes->fill($task, $input);
        $assignmentChanged = $task->isDirty(array_values(Task::ASSIGNMENT));
        if ($assignmentChanged) {
            $this->checkAssignment($changes, $task);
        }
        if ($order->approved_at !== null && $task->isDirty(['estimated_minutes', 'hourly_rate_minor'])) {
            $changes->checkBudget($project, $task->estimatedValue() - $previousValue);
        }
        if ($assignmentChanged) {
            $this->checkOverlap($actor, $task);
        }

        if ($task->isDirty('assignee_membership_id')) {
            $changes->notify('task_unassigned', $task, $order, $task, [$task->getOriginal('assignee_membership_id')]);
            $changes->notify('task_assigned', $task, $order, $task, [$task->assignee_membership_id]);
        }
        if ($changes->update($task)) {
            $changes->advance($order);
        }
        $changes->dispatchNotifications();
    }

    public function delete(Membership $actor, Task $task, int $version): void
    {
        $order = $task->workOrder;
        $changes = new WorkChanges($actor);
        $changes->checkVersion($task, $version);
        $changes->lockProject($order->project_id);
        if ($order->state !== 'draft' || $task->state !== 'to_do') {
            throw new Problem('lifecycle_conflict');
        }

        $changes->lockMemberships([$task->assignee_membership_id]);
        foreach (Comment::query()->where('organisation_id', $actor->organisation_id)->where('task_id', $task->id)->get() as $comment) {
            $changes->deleteContribution($comment, $task);
        }
        foreach (Attachment::query()->where('organisation_id', $actor->organisation_id)->where('task_id', $task->id)->get() as $attachment) {
            $changes->deleteContribution($attachment, $task);
        }
        $changes->deleteTask($task);
        $changes->advance($order);
    }

    public function transition(Membership $actor, Task $task, array $input): void
    {
        $order = $task->workOrder;
        $changes = new WorkChanges($actor);
        $changes->checkVersion($task, $input['version']);
        $changes->lockProject($order->project_id);
        $this->checkOrderIsOpen($order);

        [$allowed, $state, $action] = match ($input['action']) {
            'start' => [$task->state === 'to_do' && $task->assignee_membership_id !== null, 'in_progress', 'started'],
            'block' => [$task->state === 'in_progress', 'blocked', 'blocked'],
            'unblock' => [$task->state === 'blocked', 'in_progress', 'unblocked'],
            'finish' => [$task->state === 'in_progress', 'done', 'finished'],
            'cancel' => [in_array($task->state, Task::UNFINISHED, true), 'cancelled', 'cancelled'],
        };
        if (! $allowed || ($order->state === 'draft' && ! ($action === 'cancelled' && $task->state === 'to_do'))) {
            throw new Problem('lifecycle_conflict');
        }

        $changes->lockMemberships([$task->assignee_membership_id]);
        $task->state = $state;
        $task->last_reason = $input['reason'] ?? $task->last_reason;
        $task->actual_minutes = $input['actualMinutes'] ?? null;
        $changes->update($task, $action);

        if ($action === 'blocked') {
            $changes->notify('task_blocked', $task, $order, $task, [$order->owner_membership_id]);
            $changes->dispatchNotifications();
        }

        if ($action === 'started' && $order->state === 'approved') {
            $order->state = 'in_progress';
            $changes->update($order, 'started');
        } else {
            $changes->advance($order);
        }
    }

    private function resolveAssignee(Membership $actor, array $input): void
    {
        if (isset($input['assigneeId'])) {
            Membership::query()->where('organisation_id', $actor->organisation_id)->findOrFail($input['assigneeId']);
        }
    }

    private function checkOrderIsOpen(WorkOrder $order): void
    {
        if (! in_array($order->state, WorkOrder::OPEN_STATES, true)) {
            throw new Problem('lifecycle_conflict');
        }
    }

    private function checkAssignment(WorkChanges $changes, Task $task): void
    {
        $assignee = $task->assignee_membership_id;
        $memberships = $changes->lockMemberships([$task->getOriginal('assignee_membership_id'), $assignee]);
        if ($assignee !== null && (! $task->exists || $task->isDirty('assignee_membership_id'))) {
            $changes->checkEligibility($memberships[$assignee], 'be_assigned_tasks');
        }
    }

    private function checkOverlap(Membership $actor, Task $task): void
    {
        if ($task->scheduled_start !== null && Task::query()->where('organisation_id', $actor->organisation_id)
            ->where('assignee_membership_id', $task->assignee_membership_id)
            ->whereIn('state', Task::UNFINISHED)
            ->when($task->exists, fn ($query) => $query->whereKeyNot($task->id))
            ->where('scheduled_start', '<', $task->scheduled_end->format('Y-m-d H:i:s.uP'))
            ->where('scheduled_end', '>', $task->scheduled_start->format('Y-m-d H:i:s.uP'))
            ->exists()) {
            throw new Problem('schedule_overlap');
        }
    }
}
