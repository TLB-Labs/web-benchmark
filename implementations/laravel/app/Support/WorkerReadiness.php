<?php

namespace App\Support;

use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Redis;
use RuntimeException;

final class WorkerReadiness
{
    public static function publish(string $path, string $queue): void
    {
        $queues = array_merge(...array_column(config('horizon.defaults'), 'queue'));
        if (is_file($path) || ! in_array($queue, $queues, true)) {
            return;
        }

        DB::selectOne('SELECT 1');
        Redis::connection()->ping();
        // A replacement container gets a fresh temporary directory even when the ready mount is reused.
        $markerPrefix = sys_get_temp_dir().'/wb-horizon-';
        if (! touch($markerPrefix.$queue)) {
            throw new RuntimeException('Worker could not mark its queue ready');
        }
        foreach ($queues as $name) {
            if (! is_file($markerPrefix.$name)) {
                return;
            }
        }

        $temporary = tempnam(dirname($path), '.worker-');
        if ($temporary === false || ! rename($temporary, $path)) {
            throw new RuntimeException('Worker could not publish its ready file');
        }
    }
}
