<?php

namespace App\Http\Resources;

use App\Models\Membership;
use Illuminate\Http\Request;

final class ActivityRecordResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        $member = $request->attributes->get(Membership::class);
        $showEmail = $this->record_type !== 'membership' || $member->role->grants('manage_memberships');

        return $this->fields() + [
            'actor' => ['id' => (string) $this->actor_membership_id, 'name' => $this->actor->user->name],
            'record' => ['type' => $this->record_type, 'id' => (string) $this->record_id],
            'action' => $this->action,
            'occurredAt' => self::instant($this->occurred_at),
            'before' => self::values($this->before_values, $showEmail),
            'after' => self::values($this->after_values, $showEmail),
        ];
    }

    private static function values(?object $values, bool $showEmail): ?object
    {
        if ($values !== null && ! $showEmail) {
            $values = clone $values;
            unset($values->email);
        }

        return $values;
    }
}
