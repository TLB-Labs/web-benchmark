<?php

declare(strict_types=1);

namespace App\Directory;

use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Role;
use App\Http\Input;
use App\Http\Parameters;
use App\Http\Payload\RoleCreate;
use App\Http\Payload\RolePatch;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\HttpFoundation\Request;

final readonly class RoleCommands
{
    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private DirectoryLocks $locks,
        private OrganisationPermissions $access,
        private Input $input,
        private Activity $activity,
    ) {
    }

    public function create(int $organisationId, int $userId, Request $request): array
    {
        $this->directory->requireActiveMembership($organisationId, $userId);

        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $request): array {
            $this->locks->organisation($organisationId);
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $this->access->require($actor, PermissionName::ManageRoles);
            Parameters::query($request);
            $input = $this->input->read($request, RoleCreate::class);
            $this->access->delegate($actor, $input->permissions);
            $this->requireUniqueName($organisationId, $input->name);

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $role = new Role($organisationId, $input->name, $this->directory->permissions($input->permissions), false, $when);
            $this->entities->persist($role);
            $this->entities->flush();
            $this->activity->record($actor, 'created', 'role', $role->id, $when, null, $role->values());

            return Representation::role($role);
        });
    }

    public function update(int $organisationId, int $userId, string $targetId, Request $request): array
    {
        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $targetId, $request): array {
            [$actor, $role] = $this->target($organisationId, $userId, $targetId);
            Parameters::query($request);
            $patch = $this->input->read($request, RolePatch::class);
            $before = $role->values();
            $permissions = $patch->permissions ?? $before['permissions'];
            $this->access->delegate($actor, $permissions);

            if ($role->version !== $patch->version) {
                throw new Problem('stale_version');
            }
            if ($role->administrator) {
                throw new Problem('lifecycle_conflict');
            }
            $name = $patch->name ?? $role->name;
            $this->requireUniqueName($organisationId, $name, $role->id);

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $role->revise($name, $this->directory->permissions($permissions), $when);
            $this->activity->record($actor, 'updated', 'role', $role->id, $when, $before, $role->values());

            return Representation::role($role);
        });
    }

    public function delete(int $organisationId, int $userId, string $targetId, Request $request): void
    {
        $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $targetId, $request): void {
            [$actor, $role] = $this->target($organisationId, $userId, $targetId);
            $parameters = Parameters::query($request, [
                'version' => static fn (string $value) => Parameters::queryInteger($value, 1, 2147483647),
            ], required: ['version']);
            if ($role->version !== (int) $parameters['version']) {
                throw new Problem('stale_version');
            }
            if ($role->administrator || $role->everHeld) {
                throw new Problem('lifecycle_conflict');
            }

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $this->activity->record($actor, 'deleted', 'role', $role->id, $when, $role->values(), null);
            $this->entities->remove($role);
        });
    }

    /** @return array{Membership, Role} */
    private function target(int $organisationId, int $userId, string $targetId): array
    {
        $this->directory->requireActiveMembership($organisationId, $userId);
        $this->locks->organisation($organisationId);
        $actor = $this->directory->activeMembership($organisationId, $userId);
        $role = $this->directory->role($organisationId, Parameters::pathId($targetId, 'roleId'));
        $this->access->require($actor, PermissionName::ManageRoles);
        $this->access->delegate($actor, $role->permissions());

        return [$actor, $role];
    }

    private function requireUniqueName(int $organisationId, string $name, int $except = 0): void
    {
        if ($this->entities->getConnection()->fetchOne(
            'SELECT 1 FROM roles WHERE organisation_id = ? AND lower(btrim(name) COLLATE "C") = ? AND id <> ? LIMIT 1',
            [$organisationId, strtolower($name), $except],
        ) !== false) {
            throw new Problem('duplicate_name');
        }
    }
}
