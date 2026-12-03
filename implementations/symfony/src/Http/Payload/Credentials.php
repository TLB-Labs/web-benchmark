<?php

declare(strict_types=1);

namespace App\Http\Payload;

final readonly class Credentials implements Payload
{
    public function __construct(
        public string $email,
        #[\SensitiveParameter] public string $password,
    ) {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'email' => Fields::email(),
            'password' => Fields::password(),
        ];
    }
}
