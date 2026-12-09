<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\MembershipState;
use Symfony\Component\Validator\Constraints as Assert;

final class MembershipQuery extends PageQuery
{
    #[Assert\Choice(callback: [self::class, 'states'])]
    public string $state;

    public static function states(): array
    {
        return array_column(MembershipState::cases(), 'value');
    }
}
