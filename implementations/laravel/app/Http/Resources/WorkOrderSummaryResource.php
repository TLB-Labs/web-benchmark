<?php

namespace App\Http\Resources;

use App\Models\WorkOrder;
use Illuminate\Http\Request;

class WorkOrderSummaryResource extends RecordResource
{
    public function __construct(WorkOrder $order, private readonly string $today)
    {
        parent::__construct($order);
    }

    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'version' => $this->version,
            'number' => $this->number,
            'title' => $this->title,
            'state' => $this->state,
            'priority' => $this->priority,
            'dueDate' => $this->due_date,
            'overdue' => $this->resource->overdue($this->today),
            'owner' => ['id' => (string) $this->owner->id, 'name' => $this->owner->user->name],
            'project' => ['id' => (string) $this->project->id, 'name' => $this->project->name],
        ];
    }
}
