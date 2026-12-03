<?php

namespace App\Queue;

use Laravel\Horizon\Connectors\RedisConnector;

final class DurableHorizonConnector extends RedisConnector
{
    public function connect(array $config)
    {
        return new DurableHorizonQueue(
            $this->redis, $config['queue'], $config['connection'], $config['retry_after'],
            $config['block_for'], $config['after_commit'],
        );
    }
}
