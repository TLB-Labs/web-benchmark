<?php

declare(strict_types=1);

namespace App\Security;

use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Http\Problem;
use Symfony\Component\Security\Core\Authorization\AuthorizationCheckerInterface;

final readonly class OrganisationPermissions
{
    public function __construct(private AuthorizationCheckerInterface $security)
    {
    }

    public function allows(Membership $actor, PermissionName $permission): bool
    {
        return $this->security->isGranted($permission->value, $actor);
    }

    public function require(Membership $actor, PermissionName $permission): void
    {
        if (!$this->allows($actor, $permission)) {
            throw new Problem('forbidden');
        }
    }

    public function delegate(Membership $actor, array $permissions): void
    {
        if (!$this->security->isGranted(PermissionVoter::DELEGATE, new Delegation($actor, $permissions))) {
            throw new Problem('forbidden');
        }
    }
}
