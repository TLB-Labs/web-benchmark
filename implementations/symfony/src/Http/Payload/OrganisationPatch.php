<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class OrganisationPatch implements Payload
{
    public function __construct(
        public int $version,
        public ?string $name = null,
        public ?string $timeZone = null,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'version' => Fields::version(),
            'name' => new Optional(Fields::name()),
            'timeZone' => new Optional($fields->timeZone()),
        ];
    }
}
