<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\Parameters;
use App\Http\WorkResponses;
use App\Work\WorkOrderCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/work-orders')]
final readonly class WorkOrderController
{
    public function __construct(
        private WorkRead $read,
        private WorkOrderCommands $commands,
        private WorkResponses $responses,
    ) {
    }

    #[Route('', name: 'listWorkOrders', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->orders($id, $user->id, $request));
    }

    #[Route('', name: 'createWorkOrder', methods: ['POST'])]
    public function create(string $organisationId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $body = $this->commands->create($id, $user->id, $request);

        return $this->responses->created($body, 'getWorkOrder', 'workOrderId', $id);
    }

    #[Route('/{workOrderId}', name: 'getWorkOrder', methods: ['GET'])]
    public function get(string $organisationId, string $workOrderId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->order($id, $user->id, $workOrderId, $request));
    }

    #[Route('/{workOrderId}', name: 'updateWorkOrder', methods: ['PATCH'])]
    public function update(string $organisationId, string $workOrderId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return WorkResponses::updated($this->commands->update($id, $user->id, $workOrderId, $request));
    }

    #[Route('/{workOrderId}/transitions', name: 'transitionWorkOrder', methods: ['POST'])]
    public function transition(string $organisationId, string $workOrderId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->commands->transition($id, $user->id, $workOrderId, $request));
    }
}
