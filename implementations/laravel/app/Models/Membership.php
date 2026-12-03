<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Relations\BelongsTo;

final class Membership extends CanonicalModel
{
    protected $fillable = ['organisation_id', 'user_id', 'invited_email', 'role_id', 'state'];
    protected $attributes = ['version' => 1];

    public function organisation(): BelongsTo
    {
        return $this->belongsTo(Organisation::class);
    }

    public function role(): BelongsTo
    {
        return $this->belongsTo(Role::class);
    }

    public function user(): BelongsTo
    {
        return $this->belongsTo(User::class);
    }

    public static function activeFor(User $user, string $organisationId): self
    {
        return $user->memberships()
            ->with(['organisation', 'role.permissions'])
            ->where('organisation_id', $organisationId)
            ->where('state', 'active')
            ->firstOrFail();
    }
}
