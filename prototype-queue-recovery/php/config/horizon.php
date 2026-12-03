<?php

return [
    'use' => 'default',
    'prefix' => 'probe_horizon:',
    'fast_termination' => false,
    'defaults' => [
        'probe' => [
            'connection' => 'redis',
            'queue' => ['default'],
            'balance' => false,
            'maxProcesses' => 1,
            'tries' => 3,
            'backoff' => 2,
            'timeout' => (int) (getenv('HORIZON_TIMEOUT') ?: 125),
            'sleep' => 1,
        ],
    ],
    'environments' => ['*' => ['probe' => []]],
];
