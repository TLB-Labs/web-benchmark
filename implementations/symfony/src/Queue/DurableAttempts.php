<?php

declare(strict_types=1);

namespace App\Queue;

use App\Notification\WriteNotifications;
use App\Report\GenerateReport;
use App\Report\ReportGeneration;
use Doctrine\DBAL\Connection;
use Psr\Container\ContainerInterface;
use Symfony\Component\Messenger\Envelope;
use Symfony\Component\Messenger\Exception\RecoverableMessageHandlingException;
use Symfony\Component\Messenger\Middleware\MiddlewareInterface;
use Symfony\Component\Messenger\Middleware\StackInterface;
use Symfony\Component\Messenger\Stamp\DelayStamp;
use Symfony\Component\Messenger\Stamp\HandlerArgumentsStamp;
use Symfony\Component\Messenger\Stamp\ReceivedStamp;
use Symfony\Component\Messenger\Stamp\RedeliveryStamp;
use Symfony\Component\Messenger\Stamp\SentToFailureTransportStamp;
use Symfony\Component\Messenger\Transport\TransportInterface;
use Throwable;

final readonly class DurableAttempts implements MiddlewareInterface
{
    public function __construct(
        private Connection $database,
        private ReportGeneration $reports,
        private ContainerInterface $transports,
    ) {
    }

    public function handle(Envelope $envelope, StackInterface $stack): Envelope
    {
        $message = $envelope->getMessage();
        $queue = $envelope->last(ReceivedStamp::class)?->getTransportName();
        if (!$message instanceof Job || $queue === null || str_starts_with($queue, 'failed_')) {
            return $stack->next()->handle($envelope, $stack);
        }

        $id = $message->jobId();
        // The database session releases this lock on process death. It also
        // fences an early redelivery while a live PHP handler blocks in I/O.
        if (!$this->database->fetchOne('SELECT pg_try_advisory_lock(hashtextextended(?, 48))', [$id])) {
            throw new RecoverableMessageHandlingException('Job is still executing.', retryDelay: 2000);
        }
        try {
            return $this->process($message, $id, $queue, $envelope, $stack);
        } finally {
            if ($this->database->isConnected()) {
                $this->database->fetchOne('SELECT pg_advisory_unlock(hashtextextended(?, 48))', [$id]);
            }
        }
    }

    private function process(Job $message, string $id, string $queue, Envelope $envelope, StackInterface $stack): Envelope
    {
        $deadline = new AttemptDeadline();
        $attempt = $message instanceof GenerateReport
            ? $this->reports->start($message->reportId, $deadline)
            : $this->start($id);
        if ($attempt === null) {
            $exhausted = $message instanceof GenerateReport
                ? $this->reports->exhausted($message->reportId)
                : !$this->database->fetchOne('SELECT settled FROM job_attempts WHERE id = ?', [$id]);
            if ($exhausted) {
                $this->fail($message, $id, $queue, $envelope);
            }

            return $envelope;
        }

        try {
            $run = fn () => $stack->next()->handle($envelope->with(new HandlerArgumentsStamp([$attempt, $deadline])), $stack);
            if ($message instanceof WriteNotifications) {
                return $this->database->transactional(function () use ($run, $id, $queue, $envelope, $deadline): Envelope {
                    $result = $run();
                    $deadline->limitStatement($this->database);
                    $this->settle($id, $queue, $envelope);

                    return $result;
                });
            }
            $result = $run();
            $this->database->transactional(fn () => $this->settle($id, $queue, $envelope));

            return $result;
        } catch (Throwable) {
            // The Messenger error record must not include credentials, wire
            // diagnostics or canonical row data from dependency exceptions.
            if ($attempt < 3) {
                throw new RecoverableMessageHandlingException('Background job attempt failed.', retryDelay: 2000);
            }
            $this->fail($message, $id, $queue, $envelope);

            return $envelope;
        }
    }

    private function start(string $id): ?int
    {
        $this->database->executeStatement('INSERT INTO job_attempts (id) VALUES (?) ON CONFLICT DO NOTHING', [$id]);
        $number = $this->database->fetchOne('UPDATE job_attempts SET starts = starts + 1
            WHERE id = ? AND starts < 3 AND NOT settled RETURNING starts', [$id]);

        return $number === false ? null : (int) $number;
    }

    private function fail(Job $message, string $id, string $queue, Envelope $envelope): void
    {
        $this->database->transactional(function () use ($message, $id, $queue, $envelope): void {
            if ($message instanceof GenerateReport) {
                $this->reports->failExhausted($message->reportId);
            }
            $this->transport('failed_'.$queue)->send($envelope->with(
                new SentToFailureTransportStamp($queue), new DelayStamp(0), new RedeliveryStamp(0),
            ));
            $this->settle($id, $queue, $envelope);
        });
    }

    private function settle(string $id, string $queue, Envelope $envelope): void
    {
        if (!$envelope->getMessage() instanceof GenerateReport) {
            $this->database->executeStatement('UPDATE job_attempts SET settled = true WHERE id = ?', [$id]);
        }
        $this->transport($queue)->ack($envelope);
    }

    private function transport(string $name): TransportInterface
    {
        return $this->transports->get($name);
    }
}
