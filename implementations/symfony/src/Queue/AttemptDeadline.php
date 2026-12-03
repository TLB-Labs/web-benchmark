<?php

declare(strict_types=1);

namespace App\Queue;

use Doctrine\DBAL\Connection;
use RuntimeException;

final readonly class AttemptDeadline
{
    private int|float $end;

    public function __construct()
    {
        $this->end = hrtime(true) + 120_000_000_000;
    }

    public function remaining(): float
    {
        $seconds = ($this->end - hrtime(true)) / 1_000_000_000;
        if ($seconds <= 0) {
            throw new RuntimeException('Job attempt deadline expired.');
        }

        return $seconds;
    }

    public function limitStatement(Connection $database): void
    {
        $millis = (string) max(1, (int) ($this->remaining() * 1000));
        $database->fetchOne("SELECT set_config('statement_timeout', ?, true)", [$millis]);
    }
}
