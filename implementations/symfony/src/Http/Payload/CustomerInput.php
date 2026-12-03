<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class CustomerInput extends WorkPayload
{
    public static function fields(Fields $fields): array
    {
        return [
            'name' => Fields::name(160),
            'contactName' => new Optional(Fields::nullable(Fields::name())),
            'email' => new Optional(Fields::nullable(Fields::email())),
            'phone' => new Optional(Fields::nullable(Fields::phone())),
            'postalAddress' => new Optional(Fields::nullable(Fields::multiline(500))),
            'notes' => new Optional(Fields::nullable(Fields::multiline(4000))),
        ];
    }

    public static function patchFields(Fields $fields): array
    {
        return parent::patchFields($fields) + ['state' => new Optional(Fields::choice(['active', 'archived']))];
    }
}
