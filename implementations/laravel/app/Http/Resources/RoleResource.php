<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class RoleResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'name' => $this->name,
            'permissions' => $this->resource->permissionNames(),
            'version' => $this->version,
        ];
    }
}
