<?php

namespace App\Http\Requests;

use App\Models\Customer;

final class ManageCustomerRequest extends ManageWorkRecordRequest
{
    protected const MODEL = Customer::class;
    protected const PARAMETER = 'customerId';

    protected function fields(): array
    {
        $patch = $this->isMethod('PATCH');
        $fields = [
            'name' => [! $patch, Fields::trim(...), fn ($value) => Fields::text($value, 160)],
            'contactName' => [false, Fields::trim(...), fn ($value) => $value === null ? null : Fields::name($value)],
            'email' => [false, Fields::lowerEmail(...), fn ($value) => $value === null ? null : Fields::email($value)],
            'phone' => [false, null, fn ($value) => $value === null ? null : Fields::phone($value)],
            'postalAddress' => [false, Fields::normaliseLines(...), fn ($value) => $value === null ? null : Fields::text($value, 500, multiline: true)],
            'notes' => [false, Fields::normaliseLines(...), fn ($value) => $value === null ? null : Fields::text($value, 4000, multiline: true)],
        ];

        return $fields + ($patch ? $this->patchFields() : []);
    }
}
