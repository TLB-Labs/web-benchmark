<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ProjectQuery extends PageQuery
{
    #[Field('string', [new Assert\Choice(choices: ['active', 'archived', 'all'])], optional: true)]
    public mixed $state = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $customerId = Missing::Value;
}
