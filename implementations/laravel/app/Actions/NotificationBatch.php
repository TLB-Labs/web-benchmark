<?php

namespace App\Actions;

use App\Jobs\WriteNotifications;
use App\Models\Comment;
use App\Models\Membership;
use App\Models\Task;
use App\Models\WorkOrder;
use Carbon\CarbonImmutable;
use Illuminate\Support\Str;

final class NotificationBatch
{
    private const ORDER = [
        'task_unassigned', 'task_assigned', 'task_blocked', 'task_reopened',
        'work_order_approved', 'work_order_signed_off', 'work_order_sign_off_refused',
        'work_order_owner_changed', 'work_order_completed', 'work_order_cancelled', 'comment_added',
    ];

    private array $recipients = [];

    public function add(
        string $event, WorkOrder|Task|Comment $record, WorkOrder $order, ?Task $task, iterable $recipients,
    ): void {
        $row = [
            'event' => $event,
            'record_type' => match (true) {
                $record instanceof Task => 'task',
                $record instanceof WorkOrder => 'work_order',
                $record instanceof Comment => 'comment',
            },
            'record_id' => (string) $record->id,
            'work_order_number' => $order->number,
            'work_order_title' => $order->title,
            'task_title' => $task?->title,
        ];
        foreach ($recipients as $recipient) {
            if ($recipient !== null) {
                $this->recipients[$recipient][$event.':'.$record->id] = $row;
            }
        }
    }

    public function dispatch(Membership $actor, CarbonImmutable $now): void
    {
        unset($this->recipients[$actor->id]);
        if ($this->recipients === []) {
            return;
        }

        $active = Membership::query()->where('organisation_id', $actor->organisation_id)
            ->where('state', 'active')->whereKey(array_keys($this->recipients))->pluck('id');
        if ($active->isEmpty()) {
            return;
        }

        $rank = array_flip(self::ORDER);
        $batch = [];
        foreach ($active as $id) {
            $events = array_values($this->recipients[$id]);
            usort($events, fn ($left, $right) => ($rank[$left['event']] <=> $rank[$right['event']])
                ?: strcmp($left['record_id'], $right['record_id']));
            $batch[$id] = $events;
        }

        WriteNotifications::dispatch(
            (string) $actor->organisation_id, (string) $actor->id, (string) Str::uuid(),
            $now->format('Y-m-d H:i:s.uP'), $batch,
        )->afterCommit();
    }
}
