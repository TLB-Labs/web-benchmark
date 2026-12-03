<?php

namespace App\Support;

use App\Models\Organisation;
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
}
