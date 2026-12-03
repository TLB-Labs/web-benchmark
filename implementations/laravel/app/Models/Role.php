<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Relations\BelongsToMany;

final class Role extends CanonicalModel
{
    protected $fillable = ['organisation_id', 'name', 'is_administrator', 'ever_held'];
    protected $attributes = ['version' => 1];

    public function permissions(): BelongsToMany
    {
        return $this->belongsToMany(Permission::class, 'role_permissions')
            ->orderBy('permissions.id');
    }

    public function grants(string $permission): bool
    {
        return $this->permissions->contains('name', $permission);
    }

    public function permissionNames(): array
    {
        return $this->permissions->pluck('name')->all();
    }

    public function covers(array $permissions): bool
    {
        return array_diff($permissions, $this->permissionNames()) === [];
    }

    public function markHeld(): void
    {
        if (! $this->ever_held) {
            $this->ever_held = true;
            self::withoutTimestamps(fn () => $this->save());
        }
    }
}
