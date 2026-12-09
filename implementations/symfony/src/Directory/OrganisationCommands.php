<?php

declare(strict_types=1);

namespace App\Directory;

use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Http\Input;
use App\Http\Parameters;
use App\Http\Payload\OrganisationPatch;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\HttpFoundation\Request;

final readonly class OrganisationCommands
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

    public function update(int $organisationId, int $userId, Request $request): array
    {
        $this->directory->requireActiveMembership($organisationId, $userId);

        return $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $request): array {
            $this->locks->organisation($organisationId);
            $actor = $this->directory->activeMembership($organisationId, $userId);
            $this->access->require($actor, PermissionName::UpdateOrganisation);
            Parameters::query($request);
            $patch = $this->input->read($request, OrganisationPatch::class);

            $organisation = $this->entities->find(Organisation::class, $organisationId);
            if ($organisation->version !== $patch->version) {
                throw new Problem('stale_version');
            }

            $when = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $before = $organisation->settings();
            $organisation->revise($patch->name ?? $organisation->name, $patch->timeZone ?? $organisation->timeZone, $when);
            $this->activity->record($actor, 'updated', 'organisation', $organisationId, $when, $before, $organisation->settings());

            return Representation::organisation($organisation);
        });
    }
}
