<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\User;
use App\Models\WorkOrder;

final class WorkOrderPolicy
{
    public function create(User $user, Membership $actor): bool
    {
        return $actor->role->grants('manage_work_orders');
    }

    public function manage(User $user, WorkOrder $order, Membership $actor): bool
    {
        return $this->create($user, $actor) || $order->owner_membership_id === (string) $actor->id;
    }

    public function transition(User $user, WorkOrder $order, Membership $actor, string $action): bool
    {
        return match ($action) {
            'approve' => $actor->role->grants('approve_work_orders'),
            'complete' => $this->manage($user, $order, $actor),
            'sign_off', 'refuse_sign_off' => $actor->role->grants('sign_off_work_orders'),
            'cancel' => $this->create($user, $actor),
            default => false,
        };
    }
}
