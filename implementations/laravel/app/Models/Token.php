<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Laravel\Sanctum\PersonalAccessToken;

final class Token extends PersonalAccessToken
{
    protected $table = 'tokens';
    protected $dateFormat = 'Y-m-d H:i:s.uP';
    protected $fillable = ['digest', 'issued_at', 'expires_at'];
    protected $hidden = ['digest'];
    protected $casts = ['issued_at' => 'immutable_datetime', 'expires_at' => 'immutable_datetime'];

    public function tokenable(): BelongsTo
    {
        return $this->belongsTo(User::class, 'user_id');
    }

    public static function findToken($token): ?self
    {
        return static::with('tokenable')->where('digest', hash('sha256', $token))->first();
    }
}
