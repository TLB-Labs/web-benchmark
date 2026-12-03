<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\Task;
use App\Models\User;

final class TaskPolicy
{
    public function transition(User $user, Task $task, Membership $actor, string $action): bool
    {
        return $user->can('manage', [$task->workOrder, $actor])
            || ($action !== 'cancel' && $task->assignee_membership_id === (string) $actor->id);
    }
}
