<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class MembershipPatch extends Patch
{
    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $roleId = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['active', 'suspended'])], optional: true)]
    public mixed $state = Missing::Value;
}
