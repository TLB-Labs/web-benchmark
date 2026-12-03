<?php

declare(strict_types=1);

namespace App\Platform;

use DateTimeImmutable;
use DateTimeZone;

final readonly class BusinessClock
{
    public function __construct(private ?string $fixedTime)
    {
    }

    public function now(): DateTimeImmutable
    {
        return new DateTimeImmutable($this->fixedTime ?? 'now', new DateTimeZone('UTC'));
    }
}
