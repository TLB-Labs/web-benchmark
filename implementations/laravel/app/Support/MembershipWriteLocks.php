<?php

namespace App\Support;

use App\Models\Membership;
use App\Models\Organisation;
use App\Models\User;
use Illuminate\Support\Facades\DB;

final class MembershipWriteLocks
{
    public static function email(string $email): void
    {
        DB::selectOne('SELECT pg_advisory_xact_lock(hashtextextended(?, 0))', [$email]);
    }

    public static function organisation(int|string $id): void
    {
        Organisation::lockForUpdate()->findOrFail($id);
    }

    public static function workActor(User $user, Membership $membership): Membership
    {
        $organisationId = (string) $membership->organisation_id;
        Organisation::sharedLock()->findOrFail($organisationId, ['id']);

        return Membership::activeFor($user, $organisationId);
    }
}
