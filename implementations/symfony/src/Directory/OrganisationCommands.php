<?php

declare(strict_types=1);

namespace App\Directory;

use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Http\Payload\OrganisationPatch;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;

final readonly class OrganisationCommands
{
    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private DirectoryLocks $locks,
        private OrganisationPermissions $access,
        private Activity $activity,
    ) {
    }

    public function update(int $organisationId, int $userId, OrganisationPatch $input): array
    {
        $this->directory->requireActiveMembership($organisationId, $userId);

        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $input): array {
            $this->locks->organisation($organisationId);
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $this->access->require($actor, PermissionName::UpdateOrganisation);

            $patch = get_object_vars($input);

            $organisation = $this->entities->find(Organisation::class, $organisationId);
            if ($organisation->version !== $patch['version']) {
                throw new Problem('stale_version');
            }

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $before = $organisation->settings();
            $organisation->revise($patch['name'] ?? $organisation->name, $patch['timeZone'] ?? $organisation->timeZone, $when);
            $this->activity->record($actor, 'updated', 'organisation', $organisationId, $when, $before, $organisation->settings());

            return Representation::organisation($organisation);
        });
    }
}
