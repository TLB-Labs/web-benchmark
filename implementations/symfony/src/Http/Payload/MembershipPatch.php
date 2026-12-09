<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class MembershipPatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $roleId;

    #[Assert\Choice(choices: ['active', 'suspended'])]
    public string $state;
}
