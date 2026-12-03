<?php

declare(strict_types=1);

namespace App\Notification;

use App\Entity\Comment;
use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Queue\JobId;
use DateTimeImmutable;
use Symfony\Component\Messenger\MessageBusInterface;

final readonly class NotifyWork
{
    private const ORDER = [
        'task_unassigned', 'task_assigned', 'task_blocked', 'task_reopened',
        'work_order_approved', 'work_order_signed_off', 'work_order_sign_off_refused',
        'work_order_owner_changed', 'work_order_completed', 'work_order_cancelled', 'comment_added',
    ];

    public function __construct(private MessageBusInterface $jobs)
    {
    }

    public function taskAssignment(Membership $actor, DateTimeImmutable $when, Task $task, ?Membership $prior): void
    {
        $this->dispatch($actor, $when, [
            ['task_unassigned', $task, $task, [$prior]],
            ['task_assigned', $task, $task, [$task->assignee]],
        ], $task->workOrder);
    }

    public function orderEvent(Membership $actor, DateTimeImmutable $when, WorkOrder $order, string $event, array $recipients): void
    {
        $this->dispatch($actor, $when, [[$event, $order, null, $recipients]], $order);
    }

    public function taskBlocked(Membership $actor, DateTimeImmutable $when, Task $task): void
    {
        $this->dispatch($actor, $when, [['task_blocked', $task, $task, [$task->workOrder->owner]]], $task->workOrder);
    }

    public function signOffRefused(Membership $actor, DateTimeImmutable $when, WorkOrder $order, array $reopened): void
    {
        $events = [['work_order_sign_off_refused', $order, null, [$order->owner]]];
        foreach ($reopened as $task) {
            $events[] = ['task_reopened', $task, $task, [$task->assignee]];
        }
        $this->dispatch($actor, $when, $events, $order);
    }

    public function commentAdded(Membership $actor, DateTimeImmutable $when, Comment $comment, WorkOrder $order, ?Task $task, array $assignees): void
    {
        $this->dispatch($actor, $when, [['comment_added', $comment, $task, [$order->owner, ...$assignees]]], $order);
    }

    private function dispatch(Membership $actor, DateTimeImmutable $when, array $events, WorkOrder $order): void
    {
        $recipients = [];
        foreach ($events as [$type, $record, $task, $memberships]) {
            $recordType = match (true) {
                $record instanceof Comment => 'comment',
                $record instanceof Task => 'task',
                default => 'work_order',
            };
            $event = [
                'event' => $type, 'record_type' => $recordType, 'record_id' => (string) $record->id,
                'work_order_number' => $order->number, 'work_order_title' => $order->title, 'task_title' => $task?->title,
            ];
            foreach ($memberships as $member) {
                if ($member !== null && $member->id !== $actor->id && $member->state === MembershipState::Active) {
                    $recipients[$member->id][$type.':'.$record->id] = $event;
                }
            }
        }
        $rank = array_flip(self::ORDER);
        foreach ($recipients as &$batch) {
            $batch = array_values($batch);
            usort($batch, static fn (array $a, array $b): int => ($rank[$a['event']] <=> $rank[$b['event']])
                ?: strcmp($a['record_id'], $b['record_id']));
        }
        if ($recipients !== []) {
            $this->jobs->dispatch(new WriteNotifications(JobId::generate(), $actor->organisationId, $actor->id, $when, $recipients));
        }
    }
}
