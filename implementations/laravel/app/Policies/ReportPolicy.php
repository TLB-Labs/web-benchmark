<?php

namespace App\Policies;

use App\Models\Membership;
use App\Models\Report;
use App\Models\User;
use Illuminate\Auth\Access\Response;

final class ReportPolicy
{
    public static function eligible(Membership $requester): bool
    {
        return $requester->state === 'active' && $requester->role->grants('see_reports');
    }

    public function viewAny(User $user, Membership $requester): bool
    {
        return self::eligible($requester);
    }

    public function view(User $user, Report $report, Membership $requester): Response
    {
        return self::eligible($requester)
            && $report->requester_membership_id === (string) $requester->id
            && $report->organisation_id === $requester->organisation_id
            ? Response::allow() : Response::denyAsNotFound();
    }
}
