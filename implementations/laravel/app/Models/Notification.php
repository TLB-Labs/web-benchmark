<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;

final class Notification extends CanonicalModel
{
    protected function casts(): array
    {
        return ['event_at' => 'immutable_datetime', 'read_at' => 'immutable_datetime'];
    }

    public function scopeForRecipient(Builder $query, Membership $recipient): void
    {
        $query->where('organisation_id', $recipient->organisation_id)
            ->where('recipient_membership_id', $recipient->id);
    }

    public function actor(): BelongsTo
    {
        return $this->belongsTo(Membership::class, 'actor_membership_id');
    }

    public function events(): HasMany
    {
        return $this->hasMany(NotificationEvent::class)->orderBy('position');
    }
}
