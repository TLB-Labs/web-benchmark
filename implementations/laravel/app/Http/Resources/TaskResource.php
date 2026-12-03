<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class TaskResource extends TaskPreviewResource
{
    public function toArray(Request $request): array
    {
        $actual = $this->resource->actualValue();

        return parent::toArray($request) + $this->fields() + [
            'version' => $this->version,
            'workOrderId' => $this->work_order_id,
            'description' => $this->description,
            'estimatedMinutes' => $this->estimated_minutes,
            'actualMinutes' => $this->actual_minutes,
            'hourlyRateMinor' => $this->hourly_rate_minor,
            'scheduledStart' => $this->scheduled_start === null ? null : self::instant($this->scheduled_start),
            'scheduledEnd' => $this->scheduled_end === null ? null : self::instant($this->scheduled_end),
            'lastReason' => $this->last_reason,
            'estimatedValueMinor' => (string) $this->resource->estimatedValue(),
            'actualValueMinor' => $actual === null ? null : (string) $actual,
        ];
    }
}
