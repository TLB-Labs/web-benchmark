<?php

namespace App\Models;

use DateTimeInterface;

final class ActivityRecord extends CanonicalModel
{
    protected $fillable = [
        'organisation_id', 'actor_membership_id', 'action', 'record_type', 'record_id',
        'occurred_at', 'created_at', 'updated_at', 'before_values', 'after_values',
        'parent_type', 'parent_id', 'work_order_id',
    ];

    protected $casts = [
        'before_values' => 'object',
        'after_values' => 'object',
        'occurred_at' => 'immutable_datetime',
    ];

    public static function record(
        Membership $actor,
        string $action,
        string $type,
        CanonicalModel $record,
        DateTimeInterface $now,
        ?array $before,
        ?array $after,
        array $ancestry = [],
    ): void {
        self::create([
            'organisation_id' => $actor->organisation_id,
            'actor_membership_id' => $actor->id,
            'action' => $action,
            'record_type' => $type,
            'record_id' => $record->getKey(),
            'occurred_at' => $now,
            'created_at' => $now,
            'updated_at' => $now,
            'before_values' => $before,
            'after_values' => $after,
        ] + $ancestry);
    }
}
