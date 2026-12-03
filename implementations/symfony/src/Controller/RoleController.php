<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Directory\RoleCommands;
use App\Entity\User;
use App\Http\Parameters;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Routing\Generator\UrlGeneratorInterface;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/roles')]
final class RoleController
{
    #[Route('', name: 'listRoles', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user, DirectoryRead $directory): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($directory->roles($id, $user->id, $request));
    }

    #[Route('', name: 'createRole', methods: ['POST'])]
    public function create(
        string $organisationId,
        Request $request,
        #[CurrentUser] User $user,
        RoleCommands $commands,
        UrlGeneratorInterface $router,
    ): JsonResponse {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $role = $commands->create($id, $user->id, $request);
        $location = $router->generate('updateRole', ['organisationId' => $id, 'roleId' => $role['id']]);

        return new JsonResponse($role, 201, ['Location' => $location]);
    }

    #[Route('/{roleId}', name: 'updateRole', methods: ['PATCH'])]
    public function update(
        string $organisationId,
        string $roleId,
        Request $request,
        #[CurrentUser] User $user,
        RoleCommands $commands,
    ): JsonResponse {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($commands->update($id, $user->id, $roleId, $request));
    }

    #[Route('/{roleId}', name: 'deleteRole', methods: ['DELETE'])]
    public function delete(
        string $organisationId,
        string $roleId,
        Request $request,
        #[CurrentUser] User $user,
        RoleCommands $commands,
    ): Response {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $commands->delete($id, $user->id, $roleId, $request);

        return new Response(status: 204);
    }
}
