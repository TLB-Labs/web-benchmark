<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class Registration implements Payload
{
    public function __construct(
        public string $name,
        public string $email,
        #[\SensitiveParameter] public string $password,
        public ?OrganisationSettings $organisation = null,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'name' => Fields::name(),
            'email' => Fields::email(),
            'password' => Fields::password(),
            'organisation' => new Optional(Fields::object(OrganisationSettings::fields($fields))),
        ];
    }
}
