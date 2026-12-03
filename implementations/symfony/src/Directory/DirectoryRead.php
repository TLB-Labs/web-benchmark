<?php

declare(strict_types=1);

namespace App\Directory;

use App\Doctrine\ReadSnapshot;
use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Entity\Role;
use App\Http\Parameters;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\QueryBuilder;
use Symfony\Component\HttpFoundation\Request;

final readonly class DirectoryRead
{
    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private ReadSnapshot $snapshot,
        private OrganisationPermissions $access,
    ) {
    }

    public function organisation(int $organisationId, int $userId, Request $request): array
    {
        return $this->snapshot->read(function () use ($organisationId, $userId, $request): array {
            $this->directory->activeMembership($organisationId, $userId);
            Parameters::query($request);

            return Representation::organisation($this->entities->find(Organisation::class, $organisationId));
        });
    }

    public function memberships(int $organisationId, int $userId, Request $request): array
    {
        return $this->snapshot->read(function () use ($organisationId, $userId, $request): array {
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $parameters = $this->parameters($request, true);
            $this->directory->loadGrants([$actor->role]);
            $showEmail = $this->access->allows($actor, PermissionName::ManageMemberships);
            $query = $this->directory->membershipQuery()
                ->where('membership.organisationId = :organisation')->setParameter('organisation', $organisationId);
            $page = $this->page($query, 'membership', $parameters);
            $page['items'] = array_map(static fn (Membership $item) => Representation::membership($item, $showEmail), $page['items']);

            return $page;
        });
    }

    public function myMemberships(int $userId, Request $request): array
    {
        return $this->snapshot->read(function () use ($userId, $request): array {
            $parameters = $this->parameters($request, true);
            $query = $this->directory->membershipQuery()
                ->where('membership.user = :user')->setParameter('user', $userId);
            $page = $this->page($query, 'membership', $parameters);
            $roles = $organisationIds = [];
            foreach ($page['items'] as $membership) {
                $roles[$membership->role->id] = $membership->role;
                $organisationIds[$membership->organisationId] = $membership->organisationId;
            }
            $this->directory->loadGrants(array_values($roles));

            $organisations = [];
            if ($organisationIds !== []) {
                foreach ($this->entities->getRepository(Organisation::class)->findBy(['id' => array_values($organisationIds)]) as $record) {
                    $organisations[$record->id] = ['id' => (string) $record->id, 'name' => $record->name];
                }
            }

            $page['items'] = array_map(static fn (Membership $item) => Representation::membership($item) + [
                'organisation' => $organisations[$item->organisationId],
                'permissions' => $item->role->permissions(),
            ], $page['items']);

            return $page;
        });
    }

    public function roles(int $organisationId, int $userId, Request $request): array
    {
        return $this->snapshot->read(function () use ($organisationId, $userId, $request): array {
            $this->directory->activeMembership($organisationId, $userId);
            $parameters = $this->parameters($request, false);
            $query = $this->entities->createQueryBuilder()->select('role')->from(Role::class, 'role')
                ->where('role.organisationId = :organisation')->setParameter('organisation', $organisationId);
            $page = $this->page($query, 'role', $parameters);
            $this->directory->loadGrants($page['items']);
            $page['items'] = array_map(Representation::role(...), $page['items']);

            return $page;
        });
    }

    private function parameters(Request $request, bool $withState): array
    {
        $allowed = [
            'offset' => static fn (string $value) => Parameters::queryInteger($value, 0, 2147483647),
            'limit' => static fn (string $value) => Parameters::queryInteger($value, 1, 100),
        ];
        if ($withState) {
            $allowed['state'] = static fn (string $value) => MembershipState::tryFrom($value) === null ? 'invalid_value' : null;
        }

        return Parameters::query($request, $allowed);
    }

    private function page(QueryBuilder $query, string $alias, array $parameters): array
    {
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        if (isset($parameters['state'])) {
            $query->andWhere($alias.'.state = :state')->setParameter('state', $parameters['state']);
        }

        $total = (int) (clone $query)->select('COUNT('.$alias.'.id)')->getQuery()->getSingleScalarResult();
        $items = $offset >= $total ? [] : $query
            ->addSelect('PUBLIC_ID('.$alias.'.id) AS HIDDEN publicId')
            ->orderBy($alias.'.createdAt', 'DESC')->addOrderBy('publicId', 'ASC')
            ->setFirstResult($offset)->setMaxResults($limit)
            ->getQuery()->getResult();

        return compact('items', 'offset', 'limit', 'total');
    }
}
