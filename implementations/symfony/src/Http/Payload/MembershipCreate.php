<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class MembershipCreate
{
    #[Field('string', [
        new Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES),
        new Assert\NotBlank(payload: 'invalid_format'),
        new Assert\Regex(Wire::EMAIL),
    ])]
    public mixed $email = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])])]
    public mixed $roleId = Missing::Value;
}
