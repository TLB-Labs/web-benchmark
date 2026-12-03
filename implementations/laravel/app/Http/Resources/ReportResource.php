<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class ReportResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + $this->resource->requestValues() + [
            'finishedAt' => $this->finished_at === null ? null : self::instant($this->finished_at),
            'failureCode' => $this->failure_code,
        ];
    }
}
