<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

class CustomerSummaryResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + ['version' => $this->version, 'name' => $this->name, 'state' => $this->state];
    }
}
