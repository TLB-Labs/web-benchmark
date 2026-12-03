<?php

namespace App\Support;

use App\Models\Membership;
use App\Models\Project;
use App\Models\Task;
use App\Models\WorkOrder;
use Illuminate\Database\Eloquent\Builder;

final class ProjectRollups
{
    public static function detail(Project $project, Membership $actor): array
    {
        $orders = self::orders($project)->visibleTo($actor);
        $counts = (clone $orders)->select('state')->selectRaw('count(*) AS count')
            ->groupBy('state')->pluck('count', 'state')->all();

        $totals = self::tasks($project, $orders)
            ->selectRaw('COALESCE(SUM('.Task::ESTIMATED_VALUE.") FILTER (WHERE approved_at IS NOT NULL AND tasks.state <> 'cancelled'), 0) AS committed")
            ->selectRaw('COALESCE(SUM('.Task::ACTUAL_VALUE.") FILTER (WHERE tasks.state = 'done'), 0) AS actual")
            ->selectRaw("COUNT(*) FILTER (WHERE approved_at IS NOT NULL AND tasks.state <> 'cancelled') AS eligible")
            ->selectRaw("COUNT(*) FILTER (WHERE approved_at IS NOT NULL AND tasks.state = 'done') AS done")
            ->firstOrFail();
        $committed = (int) $totals->committed;

        return [
            'committedMinor' => (string) $committed,
            'actualValueMinor' => (string) $totals->actual,
            'remainingMinor' => (string) ($project->budget_minor - $committed),
            'progressPercent' => $totals->eligible ? intdiv(100 * $totals->done, $totals->eligible) : 0,
            'workOrderCountsByState' => $counts + array_fill_keys(WorkOrder::STATES, 0),
            'workScope' => $actor->role->grants('see_all_work') ? 'all' : 'visible',
        ];
    }

    public static function committed(Project $project): int
    {
        return (int) self::tasks($project, self::orders($project)->whereNotNull('approved_at'))
            ->where('tasks.state', '<>', 'cancelled')
            ->selectRaw('COALESCE(SUM('.Task::ESTIMATED_VALUE.'), 0) AS committed')
            ->firstOrFail()->committed;
    }

    private static function orders(Project $project): Builder
    {
        return WorkOrder::query()->where('work_orders.organisation_id', $project->organisation_id)
            ->where('project_id', $project->id);
    }

    private static function tasks(Project $project, Builder $orders): Builder
    {
        return Task::query()->where('tasks.organisation_id', $project->organisation_id)
            ->joinSub($orders->select('id', 'approved_at'), 'scoped_orders', 'scoped_orders.id', '=', 'tasks.work_order_id');
    }
}
