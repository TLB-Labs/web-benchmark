<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\PageQuery;
use App\Http\Payload\TaskInput;
use App\Http\Payload\TaskPatch;
use App\Http\Payload\TaskTransition;
use App\Http\Payload\VersionQuery;
use App\Http\WorkResponses;
use App\Work\TaskCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}')]
final readonly class TaskController
{
    public function __construct(
        private WorkRead $read,
        private TaskCommands $commands,
        private WorkResponses $responses,
    ) {
    }

    #[Route('/work-orders/{workOrderId}/tasks', name: 'listTasks', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $workOrderId,
        #[MapQueryString(validationFailedStatusCode: 400)] PageQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->tasks($organisationId, $user->id, $workOrderId, $input));
    }

    #[Route('/work-orders/{workOrderId}/tasks', name: 'createTask', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $workOrderId,
        #[MapRequestPayload(acceptFormat: 'json')] TaskInput $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $body = $this->commands->create($organisationId, $user->id, $workOrderId, $input);

        return $this->responses->created($body, 'getTask', 'taskId', $organisationId);
    }

    #[Route('/tasks/{taskId}', name: 'getTask', methods: ['GET'])]
    public function get(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $taskId,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->task($organisationId, $user->id, $taskId));
    }

    #[Route('/tasks/{taskId}', name: 'updateTask', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $taskId,
        #[MapRequestPayload(acceptFormat: 'json')] TaskPatch $input,
        #[CurrentUser] User $user,
    ): Response
    {
        return WorkResponses::updated($this->commands->update($organisationId, $user->id, $taskId, $input));
    }

    #[Route('/tasks/{taskId}/transitions', name: 'transitionTask', methods: ['POST'])]
    public function transition(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $taskId,
        #[MapRequestPayload(acceptFormat: 'json')] TaskTransition $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->commands->transition($organisationId, $user->id, $taskId, $input));
    }

    #[Route('/tasks/{taskId}', name: 'deleteTask', methods: ['DELETE'])]
    public function delete(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $taskId,
        #[MapQueryString(validationFailedStatusCode: 400)] VersionQuery $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $this->commands->delete($organisationId, $user->id, $taskId, $input);

        return new Response(status: 204);
    }
}
