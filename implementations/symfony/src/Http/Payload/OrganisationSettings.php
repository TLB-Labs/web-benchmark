<?php

declare(strict_types=1);

namespace App\Http\Payload;

final readonly class OrganisationSettings implements Payload
{
    public function __construct(
        public string $name,
        public string $currency,
        public string $timeZone,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'name' => Fields::name(),
            'currency' => Fields::choice(['EUR', 'GBP', 'JPY', 'KWD', 'USD']),
            'timeZone' => $fields->timeZone(),
        ];
    }
}
