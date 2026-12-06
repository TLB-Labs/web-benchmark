<?php

namespace App\Models;

use DateTimeInterface;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Support\Facades\DB;

final class ActivityRecord extends CanonicalModel
{
    public const TYPES = ['organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment', 'report'];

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

    public function actor(): BelongsTo
    {
        return $this->belongsTo(Membership::class, 'actor_membership_id');
    }

    public static function visibilityBranches(Membership $actor): array
    {
        if ($actor->role->grants('see_all_work')) {
            $branches = [fn (Builder $query) => $query->whereRaw(
                "record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')",
            )];
        } else {
            $orders = WorkOrder::query()->visibleTo($actor)->select('work_orders.id');
            $projects = Project::query()->visibleTo($actor)->select('projects.id');
            $customers = Customer::query()->visibleTo($actor)->select('customers.id');

            $branches = [
                fn (Builder $query) => $query->whereIn('record_type', ['organisation', 'membership', 'role']),
                fn (Builder $query) => $query->where('record_type', 'customer')->whereIn('record_id', $customers),
                fn (Builder $query) => $query->where('record_type', 'project')->whereIn('record_id', $projects),
                fn (Builder $query) => $query->where('record_type', 'work_order')->whereIn('record_id', $orders),
                fn (Builder $query) => $query->whereRaw("record_type = 'attachment' AND parent_type = 'project'")
                    ->whereIn('parent_id', $projects),
                // The retained work order ID covers deleted tasks and their contributions.
                fn (Builder $query) => $query->whereRaw("record_type IN ('task', 'comment', 'attachment')")
                    ->whereNotNull('work_order_id')->whereRaw("parent_type IS DISTINCT FROM 'project'")
                    ->whereIn('work_order_id', $orders),
            ];
        }
        if ($actor->role->grants('see_reports')) {
            $reports = DB::table('reports')->select('id')->where('organisation_id', $actor->organisation_id)
                ->where('requester_membership_id', $actor->id);
            $branches[] = fn (Builder $query) => $query->where('record_type', 'report')->whereIn('record_id', $reports);
        }

        return $branches;
    }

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
            'before_values' => $before === null ? null : (object) $before,
            'after_values' => $after === null ? null : (object) $after,
        ] + $ancestry);
    }
}
