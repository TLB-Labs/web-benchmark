<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class MembershipPatch implements Payload
{
    public function __construct(
        public int $version,
        public ?string $roleId = null,
        public ?string $state = null,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'version' => Fields::version(),
            'roleId' => new Optional(Fields::id()),
            'state' => new Optional(Fields::choice(['active', 'suspended'])),
        ];
    }
}
