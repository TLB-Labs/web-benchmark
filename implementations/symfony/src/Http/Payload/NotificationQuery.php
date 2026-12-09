<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class NotificationQuery extends PageQuery
{
    #[Field('string', [new Assert\Choice(choices: ['true', 'false'])], optional: true)]
    public mixed $read = Missing::Value;
}
