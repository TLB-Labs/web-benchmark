<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\MembershipCommands;
use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\MembershipCreate;
use App\Http\Payload\MembershipPatch;
use App\Http\Payload\MembershipQuery;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Routing\Generator\UrlGeneratorInterface;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/memberships')]
final class MembershipController
{
    #[Route('', name: 'listMemberships', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] MembershipQuery $input,
        #[CurrentUser] User $user,
        DirectoryRead $directory,
    ): JsonResponse
    {
        return new JsonResponse($directory->memberships($organisationId, $user->id, $input));
    }

    #[Route('', name: 'createMembership', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] MembershipCreate $input,
        #[CurrentUser] User $user,
        MembershipCommands $commands,
        UrlGeneratorInterface $router,
    ): JsonResponse {
        $membership = $commands->create($organisationId, $user->id, $input);
        $location = $router->generate('updateMembership', ['organisationId' => $organisationId, 'membershipId' => $membership['id']]);

        return new JsonResponse($membership, 201, ['Location' => $location]);
    }

    #[Route('/{membershipId}', name: 'updateMembership', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $membershipId,
        #[MapRequestPayload(acceptFormat: 'json')] MembershipPatch $input,
        #[CurrentUser] User $user,
        MembershipCommands $commands,
    ): Response {
        $membership = $commands->update($organisationId, $user->id, $membershipId, $input);

        return $membership === null ? new Response(status: 204) : new JsonResponse($membership);
    }
}
