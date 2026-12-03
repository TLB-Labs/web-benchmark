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
}
