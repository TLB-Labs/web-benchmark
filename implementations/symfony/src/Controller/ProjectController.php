<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\Parameters;
use App\Http\WorkResponses;
use App\Work\HierarchyCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/projects')]
final readonly class ProjectController
{
    public function __construct(
        private WorkRead $read,
        private HierarchyCommands $commands,
        private WorkResponses $responses,
    ) {
    }

    #[Route('', name: 'listProjects', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->projects($id, $user->id, $request));
    }

    #[Route('', name: 'createProject', methods: ['POST'])]
    public function create(string $organisationId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $body = $this->commands->createProject($id, $user->id, $request);

        return $this->responses->created($body, 'getProject', 'projectId', $id);
    }

    #[Route('/{projectId}', name: 'getProject', methods: ['GET'])]
    public function get(string $organisationId, string $projectId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->project($id, $user->id, $projectId, $request));
    }

    #[Route('/{projectId}', name: 'updateProject', methods: ['PATCH'])]
    public function update(string $organisationId, string $projectId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return WorkResponses::updated($this->commands->updateProject($id, $user->id, $projectId, $request));
    }
}
