<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class NotificationRead
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\IdenticalTo(true)]
    public bool $read;
}
