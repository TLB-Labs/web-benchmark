<?php

declare(strict_types=1);

namespace App\Entity;

use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'permissions')]
final class Permission
{
    use Record;

    #[ORM\Column(type: 'text', enumType: PermissionName::class)]
    public private(set) PermissionName $name;
}
