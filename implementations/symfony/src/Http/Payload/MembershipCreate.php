<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class MembershipCreate
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES)]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::EMAIL)]
    public string $email;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'id'])]
    public string $roleId;
}
