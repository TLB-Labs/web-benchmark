<?php

namespace App\Http\Resources;

use App\Models\NotificationEvent;
use Illuminate\Http\Request;

final class NotificationResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'actor' => $this->actor_type === 'worker' ? ['type' => 'worker'] : [
                'id' => (string) $this->actor_membership_id, 'name' => $this->actor->user->name,
            ],
            'occurredAt' => self::instant($this->event_at),
            'readAt' => $this->read_at === null ? null : self::instant($this->read_at),
            'events' => $this->events->map(fn (NotificationEvent $event) => [
                'type' => $event->event,
                'record' => ['type' => $event->record_type, 'id' => (string) $event->record_id],
                'workOrderNumber' => $event->work_order_number,
                'workOrderTitle' => $event->work_order_title,
                'taskTitle' => $event->task_title,
            ])->all(),
        ];
    }
}
