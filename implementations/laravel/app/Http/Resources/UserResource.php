<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class UserResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + ['name' => $this->name, 'email' => $this->email];
    }
}
