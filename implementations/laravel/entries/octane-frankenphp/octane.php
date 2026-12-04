<?php

use Laravel\Octane\Octane;

return [
    'server' => 'frankenphp',
    'state_file' => '/app/var/run/octane.json',
    'admin_socket' => '/app/var/run/caddy-admin.sock',

    // The bearer-only API never uses Laravel's cookie or payload encryption.
    'warm' => array_diff(Octane::defaultServicesToWarm(), ['encrypter']),
];
