<?php

declare(strict_types=1);

namespace App\Security;

use App\Entity\Membership;

final readonly class Delegation
{
    public function __construct(public Membership $actor, public array $permissions)
    {
    }
}
