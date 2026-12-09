<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\PermissionName;
use Symfony\Component\Validator\Constraints as Assert;

final class RolePatch extends Patch
{
    #[Text(80, optional: true)]
    public mixed $name = Missing::Value;

    #[Field('array', [new Assert\All(constraints: [new Field('string', [new Assert\Choice(callback: [PermissionName::class, 'catalogue'])])]), new Assert\Unique()], optional: true)]
    public mixed $permissions = Missing::Value;
}
