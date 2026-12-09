<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\OrganisationCommands;
use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\OrganisationPatch;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}')]
final class OrganisationController
{
    #[Route('', name: 'getOrganisation', methods: ['GET'])]
    public function get(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[CurrentUser] User $user,
        DirectoryRead $directory,
    ): JsonResponse
    {
        return new JsonResponse($directory->organisation($organisationId, $user->id));
    }

    #[Route('', name: 'updateOrganisation', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] OrganisationPatch $input,
        #[CurrentUser] User $user,
        OrganisationCommands $commands,
    ): JsonResponse
    {
        return new JsonResponse($commands->update($organisationId, $user->id, $input));
    }
}
