<?php

namespace App\Http\Requests;

final class RegisterRequest extends BodyRequest
{
    protected function fields(): array
    {
        return [
            'name' => [true, Fields::trim(...), Fields::name(...)],
            'email' => [true, Fields::lowerEmail(...), Fields::email(...)],
            'password' => [true, null, Fields::password(...)],
            'organisation' => [false, null, fn () => 'invalid_type', $this->organisationFields()],
        ];
    }

    private function organisationFields(): array
    {
        return [
            'name' => [true, Fields::trim(...), Fields::name(...)],
            'currency' => [true, null, Fields::currency(...)],
            'timeZone' => [true, null, Fields::timeZone(...)],
        ];
    }
}
