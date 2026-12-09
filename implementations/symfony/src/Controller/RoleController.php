<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\RoleCommands;
use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\PageQuery;
use App\Http\Payload\RoleCreate;
use App\Http\Payload\RolePatch;
use App\Http\Payload\VersionQuery;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Routing\Generator\UrlGeneratorInterface;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/roles')]
final class RoleController
{
    #[Route('', name: 'listRoles', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] PageQuery $input,
        #[CurrentUser] User $user,
        DirectoryRead $directory,
    ): JsonResponse
    {
        return new JsonResponse($directory->roles($organisationId, $user->id, $input));
    }

    #[Route('', name: 'createRole', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] RoleCreate $input,
        #[CurrentUser] User $user,
        RoleCommands $commands,
        UrlGeneratorInterface $router,
    ): JsonResponse {
        $role = $commands->create($organisationId, $user->id, $input);
        $location = $router->generate('updateRole', ['organisationId' => $organisationId, 'roleId' => $role['id']]);

        return new JsonResponse($role, 201, ['Location' => $location]);
    }

    #[Route('/{roleId}', name: 'updateRole', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $roleId,
        #[MapRequestPayload(acceptFormat: 'json')] RolePatch $input,
        #[CurrentUser] User $user,
        RoleCommands $commands,
    ): JsonResponse {

        return new JsonResponse($commands->update($organisationId, $user->id, $roleId, $input));
    }

    #[Route('/{roleId}', name: 'deleteRole', methods: ['DELETE'])]
    public function delete(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $roleId,
        #[MapQueryString(validationFailedStatusCode: 400)] VersionQuery $input,
        #[CurrentUser] User $user,
        RoleCommands $commands,
    ): Response {
        $commands->delete($organisationId, $user->id, $roleId, $input);

        return new Response(status: 204);
    }
}
