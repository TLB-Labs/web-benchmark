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

        // The organisation write lock coordinates these checks with archive and lifecycle commands.
        if ($project->state === 'archived' || $project->customer->state === 'archived'
            || in_array($order?->state, ['closed', 'cancelled'], true)) {
            throw new Problem('lifecycle_conflict');
        }
    }
}
