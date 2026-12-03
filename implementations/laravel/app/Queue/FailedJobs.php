<?php

namespace App\Queue;

use Illuminate\Queue\Failed\DatabaseUuidFailedJobProvider;
use Illuminate\Support\Facades\Date;

final class FailedJobs extends DatabaseUuidFailedJobProvider
{
    public function log($connection, $queue, $payload, $exception)
    {
        $uuid = json_decode($payload, true, flags: JSON_THROW_ON_ERROR)['uuid'];
        // The failed reservation may be reclaimed after a crash. Keep one record
        // and avoid storing exception messages that can include private inputs.
        $this->getTable()->insertOrIgnore([
            'uuid' => $uuid,
            'connection' => $connection,
            'queue' => $queue,
            'payload' => $payload,
            'exception' => $exception === null ? 'Job failed' : $exception::class,
            'failed_at' => Date::now(),
        ]);

        return $uuid;
    }
}
