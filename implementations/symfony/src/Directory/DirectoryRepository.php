<?php

declare(strict_types=1);

namespace App\Directory;

use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\Permission;
use App\Entity\PermissionName;
use App\Entity\RolePermission;
use App\Entity\Role;
use App\Entity\User;
use App\Http\Problem;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\QueryBuilder;

final readonly class DirectoryRepository
{
    public function __construct(private EntityManagerInterface $entities)
    {
    }

    public function requireActiveMembership(int $organisationId, int $userId): void
    {
        if ($this->entities->getConnection()->fetchOne(
            "SELECT id FROM memberships WHERE organisation_id = ? AND user_id = ? AND state = 'active'",
            [$organisationId, $userId],
        ) === false) {
            throw new Problem('not_found');
        }
    }

    public function activeMembership(int $organisationId, int $userId): Membership
    {
        return $this->membershipQuery()
            ->where('membership.organisationId = :organisation AND membership.user = :user AND membership.state = :active')
            ->setParameter('organisation', $organisationId)
            ->setParameter('user', $userId)
            ->setParameter('active', MembershipState::Active->value)
            ->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    public function membership(int $organisationId, int $id): Membership
    {
        return $this->membershipQuery()
            ->where('membership.organisationId = :organisation AND membership.id = :id')
            ->setParameter('organisation', $organisationId)
            ->setParameter('id', $id)
            ->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    public function role(int $organisationId, int $id): Role
    {
        return $this->entities->getRepository(Role::class)->findOneBy([
            'organisationId' => $organisationId, 'id' => $id,
        ]) ?? throw new Problem('not_found');
    }

    public function userByEmail(string $email): ?User
    {
        $id = $this->entities->getConnection()->fetchOne(
            'SELECT id FROM users WHERE lower(btrim(email) COLLATE "C") = ?', [$email],
        );

        return $id === false ? null : $this->entities->find(User::class, (int) $id);
    }

    /** @return list<Permission> */
    public function permissions(array $names): array
    {
        return $names === [] ? [] : $this->entities->getRepository(Permission::class)->findBy(['name' => $names]);
    }

    /** @return list<Membership> */
    public function signOffRecipients(int $organisationId): array
    {
        return $this->membershipQuery()
            ->where('membership.organisationId = :organisation AND membership.state = :active')
            ->andWhere('(SELECT COUNT(permission.id) FROM '.RolePermission::class.' grantEntry
                JOIN grantEntry.permission permission WHERE grantEntry.role = role.id AND permission.name IN (:required)) = 2')
            ->setParameter('organisation', $organisationId)->setParameter('active', MembershipState::Active->value)
            ->setParameter('required', [PermissionName::SeeAllWork->value, PermissionName::SignOffWorkOrders->value])
            ->getQuery()->getResult();
    }

    public function membershipQuery(): QueryBuilder
    {
        return $this->entities->createQueryBuilder()->select('membership', 'role', 'account')
            ->from(Membership::class, 'membership')
            ->join('membership.role', 'role')
            ->leftJoin('membership.user', 'account');
    }

    /** @param list<Role> $roles */
    public function loadGrants(array $roles): void
    {
        if ($roles === []) {
            return;
        }

        $this->entities->createQueryBuilder()
            ->select('role', 'grantEntry', 'permission')
            ->from(Role::class, 'role')
            ->leftJoin('role.grants', 'grantEntry')
            ->leftJoin('grantEntry.permission', 'permission')
            ->where('role.id IN (:ids)')
            ->setParameter('ids', array_map(static fn (Role $role) => $role->id, $roles))
            ->getQuery()->getResult();
    }
}
