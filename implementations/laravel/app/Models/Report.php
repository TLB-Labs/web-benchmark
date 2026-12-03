<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;

final class Report extends CanonicalModel
{
    public const STATES = ['queued', 'running', 'ready', 'failed'];

    protected $attributes = [
        'state' => 'queued', 'attempt_number' => 0, 'finished_at' => null, 'failure_code' => null,
    ];

    protected $casts = [
        'requester_membership_id' => 'string', 'project_id' => 'string',
        'attempt_number' => 'integer', 'finished_at' => 'immutable_datetime',
    ];

    public function scopeForRequester(Builder $query, Membership $requester): void
    {
        $query->where('organisation_id', $requester->organisation_id)
            ->where('requester_membership_id', $requester->id);
    }

    public function requestValues(): array
    {
        return [
            'requesterId' => $this->requester_membership_id,
            'fromDate' => $this->from_date,
            'toDate' => $this->to_date,
            'projectId' => $this->project_id,
            'timeZone' => $this->time_zone,
            'state' => $this->state,
        ];
    }
}
