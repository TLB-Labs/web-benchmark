<?php

return [
    'default' => 'pgsql',
    'connections' => [
        'pgsql' => [
            'driver' => 'pgsql',
            'host' => 'pg',
            'database' => 'probe',
            'username' => 'probe',
            'password' => 'probe',
        ],
    ],
    'redis' => [
        'client' => 'phpredis',
        'default' => ['host' => 'redis', 'port' => 6379, 'database' => 0],
        'cache' => ['host' => 'redis', 'port' => 6379, 'database' => 2],
    ],
];
