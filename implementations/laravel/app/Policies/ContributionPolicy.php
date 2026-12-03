<?php

namespace App\Policies;

use App\Models\Comment;
use App\Models\Contribution;
use App\Models\Membership;
use App\Models\User;

final class ContributionPolicy
{
    public function create(User $user, Membership $actor): bool
    {
        return $actor->role->grants('contribute');
    }

    public function update(User $user, Comment $comment, Membership $actor): bool
    {
        return $comment->author_membership_id === $actor->id && $actor->role->grants('contribute');
    }

    public function delete(User $user, Contribution $record, Membership $actor): bool
    {
        return $record->getAttribute($record->memberColumn()) === $actor->id
            || $actor->role->grants('manage_work_orders');
    }
}
