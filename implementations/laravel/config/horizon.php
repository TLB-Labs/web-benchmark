<?php

$worker = [
    'connection' => 'redis',
    'balance' => false,
    'maxProcesses' => 1,
    'tries' => 3,
    'backoff' => 2,
    'timeout' => 125,
    'sleep' => 1,
];

$supervisors = [
    'notifications' => $worker + ['queue' => ['notifications']],
    'file-deletions' => $worker + ['queue' => ['file-deletions']],
    'reports' => $worker + ['queue' => ['reports']],
];

return [
    'use' => 'default',
    'prefix' => 'wb_horizon:',
    'fast_termination' => false,
    'defaults' => $supervisors,
    'environments' => ['*' => array_fill_keys(array_keys($supervisors), [])],
];
