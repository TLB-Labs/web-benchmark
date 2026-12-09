<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class NotificationRead
{
    #[Field('bool', [new Assert\IdenticalTo(true)])]
    public mixed $read = Missing::Value;
}
