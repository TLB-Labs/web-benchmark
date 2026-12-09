<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ProjectPatch extends Patch
{
    #[Text(160, optional: true)]
    public mixed $name = Missing::Value;

    #[Number(0, 1000000000000, asString: true, optional: true)]
    public mixed $budgetMinor = Missing::Value;

    #[Text(4000, optional: true, nullable: true, multiline: true)]
    public mixed $description = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['active', 'archived'])], optional: true)]
    public mixed $state = Missing::Value;
}
