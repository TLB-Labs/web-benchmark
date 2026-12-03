<?php

declare(strict_types=1);

namespace App\Http\Payload;

final readonly class RoleCreate implements Payload
{
    public function __construct(
        public string $name,
        public array $permissions,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'name' => Fields::name(80),
            'permissions' => Fields::permissions(),
        ];
    }
}
