<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\Organisation;
use App\Models\User;

final class OrganisationPolicy
{
    public function update(User $user, Organisation $organisation, Membership $membership): bool
    {
        return $membership->user_id === $user->id
            && $membership->organisation_id === $organisation->id
            && $membership->state === 'active'
            && $membership->role->grants('update_organisation');
    }
}
