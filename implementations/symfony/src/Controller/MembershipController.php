<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\MembershipCommands;
use App\Entity\User;
use App\Http\Parameters;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Routing\Generator\UrlGeneratorInterface;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/memberships')]
final class MembershipController
{
    #[Route('', name: 'listMemberships', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user, DirectoryRead $directory): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($directory->memberships($id, $user->id, $request));
    }

    #[Route('', name: 'createMembership', methods: ['POST'])]
    public function create(
        string $organisationId,
        Request $request,
        #[CurrentUser] User $user,
        MembershipCommands $commands,
        UrlGeneratorInterface $router,
    ): JsonResponse {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $membership = $commands->create($id, $user->id, $request);
        $location = $router->generate('updateMembership', ['organisationId' => $id, 'membershipId' => $membership['id']]);

        return new JsonResponse($membership, 201, ['Location' => $location]);
    }

    #[Route('/{membershipId}', name: 'updateMembership', methods: ['PATCH'])]
    public function update(
        string $organisationId,
        string $membershipId,
        Request $request,
        #[CurrentUser] User $user,
        MembershipCommands $commands,
    ): Response {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $membership = $commands->update($id, $user->id, $membershipId, $request);

        return $membership === null ? new Response(status: 204) : new JsonResponse($membership);
    }
}
