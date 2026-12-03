<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\User;

final class ProjectPolicy
{
    public function manage(User $user, Membership $actor): bool
    {
        return $actor->user_id === $user->id
            && $actor->state === 'active'
            && $actor->role->grants('manage_projects');
    }
}
