<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\Parameters;
use App\Http\WorkResponses;
use App\Work\TaskCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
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
    public function list(string $organisationId, string $workOrderId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->tasks($id, $user->id, $workOrderId, $request));
    }

    #[Route('/work-orders/{workOrderId}/tasks', name: 'createTask', methods: ['POST'])]
    public function create(string $organisationId, string $workOrderId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $body = $this->commands->create($id, $user->id, $workOrderId, $request);

        return $this->responses->created($body, 'getTask', 'taskId', $id);
    }

    #[Route('/tasks/{taskId}', name: 'getTask', methods: ['GET'])]
    public function get(string $organisationId, string $taskId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->task($id, $user->id, $taskId, $request));
    }

    #[Route('/tasks/{taskId}', name: 'updateTask', methods: ['PATCH'])]
    public function update(string $organisationId, string $taskId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return WorkResponses::updated($this->commands->update($id, $user->id, $taskId, $request));
    }

    #[Route('/tasks/{taskId}/transitions', name: 'transitionTask', methods: ['POST'])]
    public function transition(string $organisationId, string $taskId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->commands->transition($id, $user->id, $taskId, $request));
    }

    #[Route('/tasks/{taskId}', name: 'deleteTask', methods: ['DELETE'])]
    public function delete(string $organisationId, string $taskId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $this->commands->delete($id, $user->id, $taskId, $request);

        return new Response(status: 204);
    }
}
