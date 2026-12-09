<?php

namespace App\Support;

use App\Models\Membership;
use App\Models\Project;
use App\Models\Task;
use App\Models\WorkOrder;

enum WorkParent: string
{
    case Project = 'project';
    case WorkOrder = 'work_order';
    case Task = 'task';

    public function resolve(Membership $actor, string $id): Project|WorkOrder|Task
    {
        return match ($this) {
            self::Project => Project::query()->visibleTo($actor)->with('customer')->findOrFail($id),
            self::WorkOrder => WorkOrder::query()->visibleTo($actor)->with('project.customer')->findOrFail($id),
            self::Task => Task::query()->visibleTo($actor)->with('workOrder.project.customer')->findOrFail($id),
        };
    }

    public function resolveForWrite(Membership $actor, string $id): Project|WorkOrder|Task
    {
        if ($this === self::Project) {
            $query = Project::query()->visibleTo($actor);
            $project = (clone $query)->sharedLock()->findOrFail($id);
            if (! $actor->role->grants('see_all_work')) {
                $query->whereKey($id)->firstOrFail(['id']);
            }
            $project->setRelation('customer', $project->customer()->sharedLock()->firstOrFail(['id', 'state']));

            return $project;
        }

        $orderId = $this === self::Task
            ? Task::query()->visibleTo($actor)->findOrFail($id, ['work_order_id'])->work_order_id
            : $id;
        // An order lock also protects its task positions, lifecycle and existence.
        $order = WorkOrder::findForWrite($actor, $orderId, shared: true);
        $project = $order->project()->sharedLock()->firstOrFail();
        $project->setRelation('customer', $project->customer()->sharedLock()->firstOrFail(['id', 'state']));
        $order->setRelation('project', $project);
        if ($this === self::WorkOrder) {
            return $order;
        }

        $task = $order->tasks()->where('organisation_id', $actor->organisation_id)->findOrFail($id);

        return $task->setRelation('workOrder', $order);
    }

    public function column(): string
    {
        return $this->value.'_id';
    }

    public static function requireWritable(Project|WorkOrder|Task $parent): void
    {
        $order = match (true) {
            $parent instanceof Task => $parent->workOrder,
            $parent instanceof WorkOrder => $parent,
            default => null,
        };
        $project = $order?->project ?? $parent;

        if ($project->state === 'archived' || $project->customer->state === 'archived'
            || in_array($order?->state, ['closed', 'cancelled'], true)) {
            throw new Problem('lifecycle_conflict');
        }
    }
}
