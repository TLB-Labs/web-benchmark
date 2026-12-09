<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\ProjectInput;
use App\Http\Payload\ProjectPatch;
use App\Http\Payload\ProjectQuery;
use App\Http\WorkResponses;
use App\Work\HierarchyCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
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
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] ProjectQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->projects($organisationId, $user->id, $input));
    }

    #[Route('', name: 'createProject', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] ProjectInput $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $body = $this->commands->createProject($organisationId, $user->id, $input);

        return $this->responses->created($body, 'getProject', 'projectId', $organisationId);
    }

    #[Route('/{projectId}', name: 'getProject', methods: ['GET'])]
    public function get(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $projectId,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->project($organisationId, $user->id, $projectId));
    }

    #[Route('/{projectId}', name: 'updateProject', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $projectId,
        #[MapRequestPayload(acceptFormat: 'json')] ProjectPatch $input,
        #[CurrentUser] User $user,
    ): Response
    {
        return WorkResponses::updated($this->commands->updateProject($organisationId, $user->id, $projectId, $input));
    }
}
