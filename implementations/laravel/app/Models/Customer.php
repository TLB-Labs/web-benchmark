<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\HasMany;

final class Customer extends CanonicalModel
{
    public const FIELDS = [
        'name' => 'name',
        'contactName' => 'contact_name',
        'email' => 'email',
        'phone' => 'phone',
        'postalAddress' => 'postal_address',
        'notes' => 'notes',
        'state' => 'state',
    ];

    protected $attributes = [
        'version' => 1, 'state' => 'active',
        'contact_name' => null, 'email' => null, 'phone' => null, 'postal_address' => null, 'notes' => null,
    ];

    public function projects(): HasMany
    {
        return $this->hasMany(Project::class);
    }

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('customers.organisation_id', $actor->organisation_id);
        if (! $actor->role->grants('see_all_work')) {
            $query->whereHas('projects', fn (Builder $projects) => $projects->visibleTo($actor));
        }
    }

    public function scopeMatchingName(Builder $query, string $search): void
    {
        $literal = strtr(strtolower($search), ['!' => '!!', '%' => '!%', '_' => '!_']);
        $query->whereRaw(
            <<<'SQL'
            translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE ? ESCAPE '!'
            SQL,
            ['%'.$literal.'%'],
        );
    }
}
