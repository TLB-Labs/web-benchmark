<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

class ProjectSummaryResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'version' => $this->version,
            'name' => $this->name,
            'state' => $this->state,
            'customer' => ['id' => (string) $this->customer->id, 'name' => $this->customer->name],
            'budgetMinor' => $this->budget_minor,
        ];
    }
}
