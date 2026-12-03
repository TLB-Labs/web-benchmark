<?php

namespace App\Queue;

use Laravel\Horizon\RedisQueue;

final class DurableHorizonQueue extends RedisQueue
{
    public function deleteReserved($queue, $job)
    {
        if ($job->hasFailed()) {
            // Keep the reservation recoverable until the terminal failure is durable.
            $this->container->make('queue.failer')->log(
                $this->getConnectionName(), $job->getQueue(), $job->getRawBody(), null,
            );
        }

        parent::deleteReserved($queue, $job);
    }
}
