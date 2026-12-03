<?php

declare(strict_types=1);

namespace App\Http\Payload;

final readonly class MembershipCreate implements Payload
{
    public function __construct(
        public string $email,
        public string $roleId,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'email' => Fields::email(),
            'roleId' => Fields::id(),
        ];
    }
}
