<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\Role;
use App\Models\User;

final class RolePolicy
{
    public function create(User $user, Membership $actor, array $proposed = []): bool
    {
        return $actor->role->grants('manage_roles') && $actor->role->covers($proposed);
    }

    public function update(User $user, Role $target, Membership $actor, array $proposed = []): bool
    {
        return $this->create($user, $actor, $proposed) && $actor->role->covers($target->permissionNames());
    }

    public function delete(User $user, Role $target, Membership $actor): bool
    {
        return $this->update($user, $target, $actor);
    }
}
