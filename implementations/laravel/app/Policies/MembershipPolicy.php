<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\Role;
use App\Models\User;

final class MembershipPolicy
{
    public function create(User $user, Membership $actor, ?Role $proposed = null): bool
    {
        return $actor->role->grants('manage_memberships')
            && ($proposed === null || $actor->role->covers($proposed->permissionNames()));
    }

    public function update(User $user, Membership $target, Membership $actor, ?Role $proposed = null): bool
    {
        return $this->create($user, $actor, $proposed)
            && $actor->role->covers($target->role->permissionNames());
    }
}
