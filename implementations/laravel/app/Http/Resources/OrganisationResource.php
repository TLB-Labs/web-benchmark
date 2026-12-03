<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class OrganisationResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'name' => $this->name,
            'currency' => $this->currency,
            'timeZone' => $this->time_zone,
            'version' => $this->version,
        ];
    }
}
