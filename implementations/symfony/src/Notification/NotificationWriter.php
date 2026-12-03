<?php

declare(strict_types=1);

namespace App\Notification;

use App\Queue\AttemptDeadline;
use App\Queue\JobId;
use DateTimeImmutable;
use Doctrine\DBAL\Connection;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

final readonly class NotificationWriter
{
    public function __construct(private Connection $database)
    {
    }

    #[AsMessageHandler]
    public function write(WriteNotifications $message, int $attempt, AttemptDeadline $deadline): void
    {
        foreach ($message->recipients as $member => $events) {
            $deadline->limitStatement($this->database);
            $this->insert($message->organisationId, $member, $message->commandId, $message->actorId, $message->when, null, $events);
        }
    }

    public function report(int $organisation, int $member, int $report, string $state, DateTimeImmutable $when): void
    {
        $this->insert($organisation, $member, JobId::generate(), null, $when, $report, [[
            'event' => 'report_'.$state, 'record_type' => 'report', 'record_id' => $report,
            'work_order_number' => null, 'work_order_title' => null, 'task_title' => null,
        ]]);
    }

    private function insert(int $org, int $member, string $command, ?int $actor, DateTimeImmutable $when, ?int $report, array $events): void
    {
        $timestamp = $when->format('Y-m-d H:i:s.uP');
        $id = $this->database->fetchOne(
            'INSERT INTO notifications (organisation_id, recipient_membership_id, command_id, actor_type, actor_membership_id,
              event_at, created_at, updated_at, report_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
              ON CONFLICT DO NOTHING RETURNING id',
            [$org, $member, $command, $actor === null ? 'worker' : 'membership', $actor, $timestamp, $timestamp, $timestamp, $report],
        );
        if ($id === false) {
            return;
        }
        foreach ($events as $index => $event) {
            $this->database->insert('notification_events', $event + [
                'organisation_id' => $org, 'notification_id' => $id, 'position' => $index + 1,
                'created_at' => $timestamp, 'updated_at' => $timestamp,
            ]);
        }
    }
}
