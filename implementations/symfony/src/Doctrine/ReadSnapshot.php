<?php

declare(strict_types=1);

namespace App\Doctrine;

use Closure;
use Doctrine\DBAL\Connection;

final readonly class ReadSnapshot
{
    public function __construct(private Connection $database)
    {
    }

    public function read(Closure $read): mixed
    {
        return $this->database->transactional(static function (Connection $database) use ($read) {
            $database->executeStatement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY');

            return $read();
        });
    }
}
