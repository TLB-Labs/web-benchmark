<?php

declare(strict_types=1);

namespace App\Queue;

use Doctrine\DBAL\Connection;
use RuntimeException;
use Symfony\Component\DependencyInjection\Attribute\Autowire;
use Symfony\Component\EventDispatcher\Attribute\AsEventListener;
use Symfony\Component\Messenger\Event\WorkerStartedEvent;
use Symfony\Component\Messenger\Event\WorkerStoppedEvent;

final readonly class WorkerReadiness
{
    public function __construct(
        private Connection $database,
        #[Autowire('%env(default::WB_WORKER_READY_FILE)%')]
        private ?string $readyFile,
    ) {
    }

    #[AsEventListener(event: WorkerStartedEvent::class)]
    public function started(): void
    {
        if ($this->readyFile === null) {
            return;
        }
        $this->database->executeQuery('SELECT id FROM messenger_messages LIMIT 1')->free();
        $this->database->executeQuery('SELECT id FROM job_attempts LIMIT 1')->free();
        $temporary = $this->readyFile.'.'.getmypid();
        try {
            if (file_put_contents($temporary, "ready\n") !== 6 || !rename($temporary, $this->readyFile)) {
                throw new RuntimeException('Could not publish worker readiness.');
            }
        } finally {
            if (is_file($temporary)) {
                unlink($temporary);
            }
        }
    }

    #[AsEventListener(event: WorkerStoppedEvent::class)]
    public function stopped(): void
    {
        if ($this->readyFile !== null && is_file($this->readyFile)) {
            unlink($this->readyFile);
        }
    }
}
