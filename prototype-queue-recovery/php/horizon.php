<?php

use Illuminate\Contracts\Console\Kernel;

require __DIR__.'/vendor/autoload.php';
require_once __DIR__.'/ProbeEvents.php';

$app = require __DIR__.'/bootstrap/app.php';
$app->make(Kernel::class)->bootstrap();

switch ($argv[1]) {
    case 'setup':
        ProbeEvents::connection()->exec(<<<'SQL'
            create table failed_jobs (
                id bigint generated always as identity primary key,
                uuid text unique, connection text, queue text, payload text,
                exception text, failed_at timestamp
            )
            SQL);
        break;
    case 'enqueue':
        $app['queue']->push(new HorizonProbe($argv[2], (int) $argv[3], $argv[4] === '1'));
        break;
    case 'status':
        $query = ProbeEvents::connection()->prepare('select count(*) from failed_jobs where payload like ?');
        $query->execute(['%'.$argv[2].'%']);
        echo $query->fetchColumn() ? "failed\n" : "no failed record\n";
        break;
    case 'work':
        pcntl_exec(PHP_BINARY, [__DIR__.'/artisan', 'horizon']);
        throw new RuntimeException('could not exec horizon');
}
