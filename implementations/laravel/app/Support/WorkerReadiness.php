<?php

namespace App\Support;

use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Redis;
use RuntimeException;

final class WorkerReadiness
{
    public static function publish(string $path): void
    {
        if (is_file($path)) {
            return;
        }

        DB::selectOne('SELECT 1');
        Redis::connection()->ping();
        $temporary = tempnam(dirname($path), '.worker-');
        if ($temporary === false || ! rename($temporary, $path)) {
            throw new RuntimeException('Worker could not publish its ready file');
        }
    }
}
