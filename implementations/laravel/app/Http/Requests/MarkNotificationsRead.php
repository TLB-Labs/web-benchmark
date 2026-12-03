<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Models\Notification;
use App\Support\QueryParameters;

final class MarkNotificationsRead extends BodyRequest
{
    public function authorize(): bool
    {
        if ($this->route('notificationId') !== null) {
            $id = QueryParameters::pathId($this, 'notificationId');
            $recipient = $this->attributes->get(Membership::class);
            Notification::query()->forRecipient($recipient)->findOrFail($id);
        }

        return true;
    }

    protected function fields(): array
    {
        return [
            'read' => [true, null, fn ($value) => match (true) {
                ! is_bool($value) => 'invalid_type',
                ! $value => 'invalid_value',
                default => null,
            }],
        ];
    }
}
