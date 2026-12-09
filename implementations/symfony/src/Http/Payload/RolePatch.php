<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\PermissionName;
use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class RolePatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Length(min: 1, max: 80)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\All(constraints: [new Assert\Sequentially([new Assert\NotNull(payload: 'invalid_type'), new Assert\Type('string'), new Assert\Choice(callback: [PermissionName::class, 'catalogue'])])])]
    #[Assert\Unique()]
    public array $permissions;
}
