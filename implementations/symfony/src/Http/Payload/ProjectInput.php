<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class ProjectInput extends WorkPayload
{
    public static function fields(Fields $fields): array
    {
        return [
            'customerId' => Fields::id(),
            'name' => Fields::name(160),
            'budgetMinor' => Fields::amount(1000000000000),
            'description' => new Optional(Fields::nullable(Fields::multiline(4000))),
        ];
    }

    public static function patchFields(Fields $fields): array
    {
        return parent::patchFields($fields) + ['state' => new Optional(Fields::choice(['active', 'archived']))];
    }
}
