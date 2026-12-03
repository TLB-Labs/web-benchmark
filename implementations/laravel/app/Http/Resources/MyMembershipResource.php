<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class MyMembershipResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'userId' => (string) $this->user_id,
            'name' => $request->user()->name,
            'role' => ['id' => (string) $this->role_id, 'name' => $this->role->name],
            'state' => $this->state,
            'version' => $this->version,
            'organisation' => ['id' => (string) $this->organisation_id, 'name' => $this->organisation->name],
            'permissions' => $this->role->permissions->pluck('name')->all(),
        ];
    }
}
