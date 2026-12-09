<?php

namespace App\Console\Commands;

use Illuminate\Console\Command;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Redis;

final class InspectQueue extends Command
{
    protected $signature = 'queue:inspect';
    protected $description = 'Report current queue counts and durable terminal failures';

    public function handle(): int
    {
        $redis = Redis::connection();
        $failures = DB::table('failed_jobs')->selectRaw('queue, COUNT(*) AS total')
            ->groupBy('queue')->pluck('total', 'queue');
        $queues = [];
        $supervisors = config('horizon.defaults');
        foreach (array_merge(...array_column($supervisors, 'queue')) as $name) {
            $keys = "queues:$name";
            [$queued, $running, $retries] = $redis->transaction(function ($transaction) use ($keys): void {
                $transaction->llen($keys);
                $transaction->zcard("$keys:reserved");
                $transaction->zcard("$keys:delayed");
            });
            $queues[$name] = [
                'queued' => $queued,
                'running' => $running,
                'scheduled_retries' => $retries,
                'terminal_failures' => (int) ($failures[$name] ?? 0),
            ];
        }
        $this->line(json_encode($queues, JSON_THROW_ON_ERROR));

        return self::SUCCESS;
    }
}
