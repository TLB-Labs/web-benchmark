<?php

namespace App\Http\Requests;

final class SessionRequest extends BodyRequest
{
    protected function fields(): array
    {
        return [
            'email' => [true, Fields::lowerEmail(...), Fields::email(...)],
            'password' => [true, null, Fields::password(...)],
        ];
    }
}
