<?php

namespace App\Http\Resources;

use App\Models\Membership;
use Illuminate\Http\Request;

final class MembershipResource extends RecordResource
{
    public function __construct(Membership $membership, private readonly bool $withEmail)
    {
        parent::__construct($membership);
    }

    public function toArray(Request $request): array
    {
        $fields = $this->fields() + [
            'userId' => $this->user_id === null ? null : (string) $this->user_id,
            'name' => $this->user?->name,
            'role' => ['id' => (string) $this->role_id, 'name' => $this->role->name],
            'state' => $this->state,
            'version' => $this->version,
        ];
        if ($this->withEmail) {
            $fields['email'] = strtolower($this->user?->email ?? $this->invited_email);
        }

        return $fields;
    }
}
