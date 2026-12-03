<?php

return [
    'default' => 'pgsql',
    'redis' => [
        'client' => 'phpredis',
        'default' => ['url' => null],
    ],
    'connections' => [
        'pgsql' => [
            'driver' => 'pgsql',
            'url' => null, // The provider reads runtime bindings after loading the cached config.
            'charset' => 'utf8',
            'search_path' => 'public',
            'timezone' => 'UTC',
            'options' => [PDO::ATTR_PERSISTENT => false, PDO::ATTR_TIMEOUT => 2],
        ],
    ],
];
