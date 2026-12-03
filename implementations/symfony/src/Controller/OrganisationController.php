<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\OrganisationCommands;
use App\Entity\User;
use App\Http\Parameters;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}')]
final class OrganisationController
{
    #[Route('', name: 'getOrganisation', methods: ['GET'])]
    public function get(string $organisationId, Request $request, #[CurrentUser] User $user, DirectoryRead $directory): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($directory->organisation($id, $user->id, $request));
    }

    #[Route('', name: 'updateOrganisation', methods: ['PATCH'])]
    public function update(string $organisationId, Request $request, #[CurrentUser] User $user, OrganisationCommands $commands): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($commands->update($id, $user->id, $request));
    }
}
