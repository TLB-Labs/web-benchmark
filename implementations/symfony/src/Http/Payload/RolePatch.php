<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class RolePatch implements Payload
{
    public function __construct(
        public int $version,
        public ?string $name = null,
        public ?array $permissions = null,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'version' => Fields::version(),
            'name' => new Optional(Fields::name(80)),
            'permissions' => new Optional(Fields::permissions()),
        ];
    }
}
