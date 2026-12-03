<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\BelongsTo;

final class Task extends CanonicalModel
{
    public const ESTIMATED_VALUE = '(estimated_minutes * hourly_rate_minor + 30) / 60';
    public const ACTUAL_VALUE = '(actual_minutes * hourly_rate_minor + 30) / 60';
    public const UNFINISHED = ['to_do', 'in_progress', 'blocked'];
    public const ACTIONS = ['start', 'block', 'unblock', 'finish', 'cancel'];
    public const ASSIGNMENT = [
        'assigneeId' => 'assignee_membership_id',
        'scheduledStart' => 'scheduled_start', 'scheduledEnd' => 'scheduled_end',
    ];
    public const EDITABLE = self::ASSIGNMENT + [
        'title' => 'title', 'description' => 'description', 'position' => 'position',
        'estimatedMinutes' => 'estimated_minutes', 'hourlyRateMinor' => 'hourly_rate_minor',
    ];
    public const ACTIVITY = self::EDITABLE + [
        'workOrderId' => 'work_order_id', 'actualMinutes' => 'actual_minutes',
        'lastReason' => 'last_reason', 'state' => 'state',
    ];

    protected $attributes = [
        'version' => 1, 'state' => 'to_do', 'description' => null, 'actual_minutes' => null,
        'assignee_membership_id' => null, 'scheduled_start' => null, 'scheduled_end' => null, 'last_reason' => null,
    ];

    protected $casts = [
        'work_order_id' => 'string', 'assignee_membership_id' => 'string', 'hourly_rate_minor' => 'string',
        'scheduled_start' => 'immutable_datetime', 'scheduled_end' => 'immutable_datetime',
    ];

    public function workOrder(): BelongsTo
    {
        return $this->belongsTo(WorkOrder::class);
    }

    public function assignee(): BelongsTo
    {
        return $this->belongsTo(Membership::class, 'assignee_membership_id');
    }

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('tasks.organisation_id', $actor->organisation_id)
            ->whereHas('workOrder', fn (Builder $order) => $order->visibleTo($actor));
    }

    public function scopeInTaskOrder(Builder $query): void
    {
        $query->orderBy('position')->orderByRaw('id::text COLLATE "C"');
    }

    public function estimatedValue(): int
    {
        return self::value($this->estimated_minutes, $this->hourly_rate_minor);
    }

    public function actualValue(): ?int
    {
        return $this->state === 'done' ? self::value($this->actual_minutes, $this->hourly_rate_minor) : null;
    }

    private static function value(int $minutes, string $rate): int
    {
        return intdiv($minutes * (int) $rate + 30, 60);
    }
}
