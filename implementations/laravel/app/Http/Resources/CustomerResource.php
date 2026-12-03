<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class CustomerResource extends CustomerSummaryResource
{
    public function toArray(Request $request): array
    {
        return parent::toArray($request) + [
            'contactName' => $this->contact_name,
            'email' => $this->email,
            'phone' => $this->phone,
            'postalAddress' => $this->postal_address,
            'notes' => $this->notes,
        ];
    }
}
