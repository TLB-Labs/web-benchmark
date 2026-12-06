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

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('activity_records.organisation_id', $actor->organisation_id)
            ->where(function (Builder $visible) use ($actor): void {
                $visible->whereIn('record_type', ['organisation', 'membership', 'role']);
                if ($actor->role->grants('see_reports')) {
                    $visible->orWhere(fn (Builder $records) => $records->where('record_type', 'report')
                        ->whereIn('record_id', DB::table('reports')->select('id')
                            ->where('reports.organisation_id', $actor->organisation_id)
                            ->where('reports.requester_membership_id', $actor->id)));
                }
                if ($actor->role->grants('see_all_work')) {
                    $visible->orWhereIn('record_type', ['customer', 'project', 'work_order', 'task', 'comment', 'attachment']);

                    return;
                }

                $visible->orWhere(fn (Builder $records) => $records->where('record_type', 'customer')
                    ->whereExists(Customer::query()->visibleTo($actor)->selectRaw('1')
                        ->whereColumn('customers.id', 'activity_records.record_id')));
                $visible->orWhere(fn (Builder $records) => $records->where('record_type', 'project')
                    ->whereExists(Project::query()->visibleTo($actor)->selectRaw('1')
                        ->whereColumn('projects.id', 'activity_records.record_id')));
                $visible->orWhere(fn (Builder $records) => $records->where('record_type', 'attachment')
                    ->where('parent_type', 'project')
                    ->whereExists(Project::query()->visibleTo($actor)->selectRaw('1')
                        ->whereColumn('projects.id', 'activity_records.parent_id')));

                $visible->orWhere(fn (Builder $records) => $records->where('record_type', 'work_order')
                    ->whereExists(WorkOrder::query()->visibleTo($actor)->selectRaw('1')
                        ->whereColumn('work_orders.id', 'activity_records.record_id')));

                // A task and its work order have identical visibility. The retained
                // work order ID remains usable even if the task and its children are gone.
                $visible->orWhere(fn (Builder $records) => $records
                    ->whereIn('record_type', ['task', 'comment', 'attachment'])
                    ->whereExists(WorkOrder::query()->visibleTo($actor)->selectRaw('1')
                        ->whereColumn('work_orders.id', 'activity_records.work_order_id')));
            });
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
