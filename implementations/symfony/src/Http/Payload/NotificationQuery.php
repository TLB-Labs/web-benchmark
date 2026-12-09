<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class NotificationQuery extends PageQuery
{
    #[Assert\Choice(choices: ['true', 'false'])]
    public string $read;
}
