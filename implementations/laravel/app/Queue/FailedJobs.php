<?php

namespace App\Queue;

use App\Actions\ReportAttempts;
use Illuminate\Queue\Failed\DatabaseUuidFailedJobProvider;
use Illuminate\Support\Facades\Date;

final class FailedJobs extends DatabaseUuidFailedJobProvider
{
    public function log($connection, $queue, $payload, $exception)
    {
        $data = json_decode($payload, true, flags: JSON_THROW_ON_ERROR);
        $uuid = $data['uuid'];
        // The failed reservation may be reclaimed after a crash. Keep one record
        // and avoid storing exception messages that can include private inputs.
        $this->getTable()->getConnection()->transaction(function () use ($data, $uuid, $connection, $queue, $payload, $exception): void {
            if (isset($data['report'])) {
                app(ReportAttempts::class)->fail($data['report']['organisation'], $data['report']['id']);
            }

            $this->getTable()->insertOrIgnore([
                'uuid' => $uuid,
                'connection' => $connection,
                'queue' => $queue,
                'payload' => $payload,
                'exception' => $exception === null ? 'Job failed' : $exception::class,
                'failed_at' => Date::now(),
            ]);
        });

        return $uuid;
    }
}
