<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\PermissionName;
use Symfony\Component\Validator\Constraints as Assert;

final class RoleCreate
{
    #[Text(80)]
    public mixed $name = Missing::Value;

    #[Field('array', [new Assert\All(constraints: [new Field('string', [new Assert\Choice(callback: [PermissionName::class, 'catalogue'])])]), new Assert\Unique()])]
    public mixed $permissions = Missing::Value;
}
