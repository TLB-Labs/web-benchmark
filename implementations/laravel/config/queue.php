<?php

return [
    'default' => 'redis',
    'connections' => [
        'redis' => [
            'driver' => 'durable-horizon',
            'connection' => 'default',
            'queue' => 'notifications',
            'retry_after' => 135,
            'block_for' => 1,
            'after_commit' => true,
        ],
    ],
    'failed' => ['driver' => 'database-uuids', 'database' => 'pgsql', 'table' => 'failed_jobs'],
];
