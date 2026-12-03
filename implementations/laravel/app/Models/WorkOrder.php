<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\HasMany;

final class WorkOrder extends CanonicalModel
{
    public const STATES = ['draft', 'approved', 'in_progress', 'completed', 'closed', 'cancelled'];

    public function tasks(): HasMany
    {
        return $this->hasMany(Task::class);
    }

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('work_orders.organisation_id', $actor->organisation_id);
        if (! $actor->role->grants('see_all_work')) {
            $query->where(function (Builder $orders) use ($actor): void {
                $orders->where('owner_membership_id', $actor->id)
                    ->orWhereHas('tasks', fn (Builder $tasks) => $tasks
                        ->where('organisation_id', $actor->organisation_id)
                        ->where('assignee_membership_id', $actor->id));
            });
        }
    }
}
