<?php

declare(strict_types=1);

namespace App\Directory;

use App\Doctrine\ReadSnapshot;
use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\PermissionName;
use App\Http\Parameters;
use App\Http\Payload\MembershipCreate;
use App\Http\Payload\MembershipPatch;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\Representation;
use App\Http\RequestMapping;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;

final readonly class MembershipCommands
{
    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private DirectoryLocks $locks,
        private OrganisationPermissions $access,
        private ReadSnapshot $snapshot,
        private RequestMapping $mapping,
        private Activity $activity,
    ) {
    }

    public function create(int $organisationId, int $userId, Request $request): array
    {
        // Check permission before parsing the email used for the first write lock.
        $this->snapshot->read(function () use ($organisationId, $userId): void {
            $this->access->require($this->directory->activeMembership($organisationId, $userId), PermissionName::ManageMemberships);
        });
        QueryShape::check($request);
        $input = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] MembershipCreate $input) => $input);
        $this->entities->clear();

        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $input): array {
            $this->locks->email($input->email);
            $this->locks->organisation($organisationId);
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $this->access->require($actor, PermissionName::ManageMemberships);
            $role = $this->directory->role($organisationId, (int) $input->roleId);
            $this->access->delegate($actor, $role->permissions());

            $user = $this->directory->userByEmail($input->email);
            $database = $this->entities->getConnection();
            if ($database->fetchOne(
                <<<'SQL'
                    SELECT 1 FROM memberships
                    WHERE organisation_id = ? AND
                        (user_id = ? OR (state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = ?))
                    LIMIT 1
                    SQL,
                [$organisationId, $user?->id, $input->email],
            ) !== false) {
                throw new Problem('duplicate_membership');
            }

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $membership = new Membership($organisationId, $role, $user, $input->email, $when);
            $this->entities->persist($membership);
            $this->entities->flush();
            $this->activity->record($actor, 'created', 'membership', $membership->id, $when, null, $membership->values());

            return Representation::membership($membership, true);
        });
    }

    public function update(int $organisationId, int $userId, string $targetId, Request $request): ?array
    {
        $this->directory->requireActiveMembership($organisationId, $userId);

        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $targetId, $request): ?array {
            $this->locks->organisation($organisationId);
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $id = Parameters::pathId($targetId, 'membershipId');
            $this->locks->membership($organisationId, $id);
            $membership = $this->directory->membership($organisationId, $id);
            $this->access->require($actor, PermissionName::ManageMemberships);
            $this->access->delegate($actor, $membership->role->permissions());

            QueryShape::check($request);
            $patch = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] MembershipPatch $input) => $input)->fields();
            $role = !isset($patch['roleId']) ? $membership->role : $this->directory->role($organisationId, (int) $patch['roleId']);
            $this->access->delegate($actor, $role->permissions());
            if ($membership->version !== $patch['version']) {
                throw new Problem('stale_version');
            }

            $state = !isset($patch['state']) ? $membership->state : MembershipState::from($patch['state']);
            if (($membership->state === MembershipState::Invited && isset($patch['state']))
                || ($membership->state === MembershipState::Active && $state === MembershipState::Suspended
                    && $this->hasUnfinishedWork($membership))) {
                throw new Problem('lifecycle_conflict');
            }
            if ($membership->state === MembershipState::Active && $membership->role->administrator
                && ($state !== MembershipState::Active || !$role->administrator)
                && !$this->hasAnotherAdministrator($membership)) {
                throw new Problem('last_administrator');
            }

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $before = $membership->values();
            $changedState = $state !== $membership->state;
            $membership->revise($role, $state, $when);
            $action = match ($changedState ? $state : null) {
                MembershipState::Suspended => 'suspended',
                MembershipState::Active => 'resumed',
                default => 'updated',
            };
            $this->activity->record($actor, $action, 'membership', $id, $when, $before, $membership->values());

            return $actor->state !== MembershipState::Active ? null : Representation::membership(
                $membership, $this->access->allows($actor, PermissionName::ManageMemberships),
            );
        });
    }

    private function hasUnfinishedWork(Membership $membership): bool
    {
        $database = $this->entities->getConnection();

        return $database->fetchOne(
            <<<'SQL'
                SELECT 1 FROM tasks WHERE organisation_id = ? AND assignee_membership_id = ?
                    AND state IN ('to_do', 'in_progress', 'blocked')
                UNION ALL
                SELECT 1 FROM work_orders WHERE organisation_id = ? AND owner_membership_id = ?
                    AND state NOT IN ('closed', 'cancelled')
                LIMIT 1
                SQL,
            [$membership->organisationId, $membership->id, $membership->organisationId, $membership->id],
        ) !== false;
    }

    private function hasAnotherAdministrator(Membership $membership): bool
    {
        return $this->entities->getConnection()->fetchOne(
            <<<'SQL'
                SELECT 1 FROM memberships
                WHERE organisation_id = ? AND role_id = ? AND state = 'active' AND id <> ?
                LIMIT 1
                SQL,
            [$membership->organisationId, $membership->role->id, $membership->id],
        ) !== false;
    }
}
