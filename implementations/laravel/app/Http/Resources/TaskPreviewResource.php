<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

class TaskPreviewResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return [
            'id' => (string) $this->id,
            'title' => $this->title,
            'state' => $this->state,
            'position' => $this->position,
            'assignee' => $this->assignee === null ? null : [
                'id' => (string) $this->assignee->id,
                'name' => $this->assignee->user->name,
            ],
        ];
    }
}
