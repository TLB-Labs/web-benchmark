<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;

final class Project extends CanonicalModel
{
    public const FIELDS = [
        'name' => 'name',
        'description' => 'description',
        'customerId' => 'customer_id',
        'budgetMinor' => 'budget_minor',
        'state' => 'state',
    ];

    protected $attributes = ['version' => 1, 'state' => 'active', 'description' => null];

    protected $casts = ['customer_id' => 'string', 'budget_minor' => 'string'];

    public function customer(): BelongsTo
    {
        return $this->belongsTo(Customer::class);
    }

    public function workOrders(): HasMany
    {
        return $this->hasMany(WorkOrder::class);
    }

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('projects.organisation_id', $actor->organisation_id);
        if (! $actor->role->grants('see_all_work')) {
            $query->whereHas('workOrders', fn (Builder $orders) => $orders->visibleTo($actor));
        }
    }
}
