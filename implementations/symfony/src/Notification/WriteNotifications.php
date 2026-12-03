<?php

declare(strict_types=1);

namespace App\Notification;

use App\Queue\Job;
use DateTimeImmutable;

final readonly class WriteNotifications implements Job
{
    public function __construct(
        public string $commandId,
        public int $organisationId,
        public int $actorId,
        public DateTimeImmutable $when,
        public array $recipients,
    ) {
    }

    public function jobId(): string
    {
        return $this->commandId;
    }
}
