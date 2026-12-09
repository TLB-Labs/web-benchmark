<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class CustomerQuery extends PageQuery
{
    #[Field('string', [new Assert\Choice(choices: ['active', 'archived', 'all'])], optional: true)]
    public mixed $state = Missing::Value;

    #[Text(100, optional: true)]
    public mixed $q = Missing::Value;
}
