<?php

return [
    'use' => 'default',
    'prefix' => 'wb_horizon:',
    'fast_termination' => false,
    'defaults' => [
        'jobs' => [
            'connection' => 'redis',
            'queue' => ['notifications', 'file-deletions', 'reports'],
            'balance' => false,
            'maxProcesses' => 1,
            'tries' => 3,
            'backoff' => 2,
            'timeout' => 125,
            'sleep' => 1,
        ],
    ],
    'environments' => ['*' => ['jobs' => []]],
];
