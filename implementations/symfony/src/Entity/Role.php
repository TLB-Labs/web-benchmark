<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\Common\Collections\ArrayCollection;
use Doctrine\Common\Collections\Collection;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'roles')]
final class Role
{
    use VersionedRecord;

    /** @var Collection<int, RolePermission> */
    #[ORM\OneToMany(mappedBy: 'role', targetEntity: RolePermission::class, cascade: ['persist'], orphanRemoval: true)]
    private Collection $grants;

    #[ORM\Column(name: 'is_administrator')]
    public private(set) bool $administrator;

    #[ORM\Column]
    public private(set) bool $everHeld = false;

    /** @param list<Permission> $permissions */
    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public private(set) int $organisationId,
        #[ORM\Column(type: 'text')]
        public private(set) string $name,
        array $permissions,
        bool $administrator,
        DateTimeImmutable $when,
    ) {
        $this->administrator = $administrator;
        $this->grants = new ArrayCollection();
        $this->replaceGrants($permissions, $when);
        $this->stamp($when);
    }

    /** @return list<string> */
    public function permissions(): array
    {
        $names = $this->grants->map(static fn (RolePermission $grant) => $grant->permission->name->value);

        return array_values(array_intersect(PermissionName::catalogue(), $names->toArray()));
    }

    public function markHeld(): void
    {
        $this->everHeld = true;
    }

    /** @param list<Permission> $permissions */
    public function revise(string $name, array $permissions, DateTimeImmutable $when): void
    {
        $grantsChanged = $this->replaceGrants($permissions, $when);
        if ($this->name !== $name || $grantsChanged) {
            $this->name = $name;
            $this->advanceVersion($when);
        }
    }

    /** @param list<Permission> $permissions */
    private function replaceGrants(array $permissions, DateTimeImmutable $when): bool
    {
        $wanted = [];
        foreach ($permissions as $permission) {
            $wanted[$permission->id] = $permission;
        }
        $removed = false;
        foreach ($this->grants as $grant) {
            $id = $grant->permission->id;
            if (isset($wanted[$id])) {
                unset($wanted[$id]);
            } else {
                $this->grants->removeElement($grant);
                $removed = true;
            }
        }
        foreach ($wanted as $permission) {
            $this->grants->add(new RolePermission($this, $permission, $when));
        }

        return $removed || $wanted !== [];
    }

    public function values(): array
    {
        return ['name' => $this->name, 'permissions' => $this->permissions()];
    }
}
