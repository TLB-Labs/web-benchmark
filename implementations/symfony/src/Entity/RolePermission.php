<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'role_permissions')]
final class RolePermission
{
    use Record;

    #[ORM\Column(type: 'bigint')]
    private int $organisationId;

    public function __construct(
        #[ORM\ManyToOne(inversedBy: 'grants'), ORM\JoinColumn(nullable: false)]
        private Role $role,
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public private(set) Permission $permission,
        DateTimeImmutable $when,
    ) {
        $this->organisationId = $role->organisationId;
        $this->stamp($when);
    }
}
