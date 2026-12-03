<?php

namespace App\Support;

use Illuminate\Support\Facades\DB;
use PDOException;

final class Readiness
{
    public function check(): void
    {
        try {
            DB::selectOne('SELECT 1');
        } catch (PDOException) {
            throw new Problem('service_unavailable');
        }
    }
}
