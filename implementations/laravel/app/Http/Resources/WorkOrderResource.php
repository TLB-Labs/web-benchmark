<?php

namespace App\Http\Resources;

use App\Models\Task;
use App\Models\WorkOrder;
use Illuminate\Http\Request;

final class WorkOrderResource extends WorkOrderSummaryResource
{
    public function __construct(WorkOrder $order, string $today, private readonly array $details)
    {
        parent::__construct($order, $today);
    }

    public static function detail(WorkOrder $order, string $today): self
    {
        $order->load(['project.customer:id,name', 'owner.user:id,name']);
        $tasks = $order->tasks()->where('organisation_id', $order->organisation_id);
        $totals = (clone $tasks)
            ->selectRaw('COALESCE(SUM('.Task::ESTIMATED_VALUE.") FILTER (WHERE state <> 'cancelled'), 0) AS estimated")
            ->selectRaw('COALESCE(SUM('.Task::ACTUAL_VALUE.") FILTER (WHERE state = 'done'), 0) AS actual")
            ->selectRaw("COUNT(*) FILTER (WHERE state <> 'cancelled') AS eligible")
            ->selectRaw("COUNT(*) FILTER (WHERE state = 'done') AS done")
            ->firstOrFail();
        $preview = $tasks->inTaskOrder()->with('assignee.user:id,name')->limit(10)->get();

        return new self($order, $today, [
            'estimatedValueMinor' => (string) $totals->estimated,
            'actualValueMinor' => (string) $totals->actual,
            'progressPercent' => $totals->eligible ? intdiv(100 * $totals->done, $totals->eligible) : 0,
            'taskPreview' => TaskPreviewResource::collection($preview),
        ]);
    }

    public function toArray(Request $request): array
    {
        $fields = parent::toArray($request);
        $fields['project']['customer'] = [
            'id' => (string) $this->project->customer->id,
            'name' => $this->project->customer->name,
        ];

        return $fields + $this->details + [
            'description' => $this->description,
            'lastReason' => $this->last_reason,
            'closedAt' => $this->closed_at === null ? null : self::instant($this->closed_at),
        ];
    }
}
