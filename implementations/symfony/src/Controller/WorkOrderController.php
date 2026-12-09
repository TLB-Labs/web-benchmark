<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\WorkOrderInput;
use App\Http\Payload\WorkOrderPatch;
use App\Http\Payload\WorkOrderQuery;
use App\Http\Payload\WorkOrderTransition;
use App\Http\WorkResponses;
use App\Work\WorkOrderCommands;
use App\Work\WorkRead;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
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
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] WorkOrderQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->orders($organisationId, $user->id, $input));
    }

    #[Route('', name: 'createWorkOrder', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] WorkOrderInput $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $body = $this->commands->create($organisationId, $user->id, $input);

        return $this->responses->created($body, 'getWorkOrder', 'workOrderId', $organisationId);
    }

    #[Route('/{workOrderId}', name: 'getWorkOrder', methods: ['GET'])]
    public function get(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $workOrderId,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->order($organisationId, $user->id, $workOrderId));
    }

    #[Route('/{workOrderId}', name: 'updateWorkOrder', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $workOrderId,
        #[MapRequestPayload(acceptFormat: 'json')] WorkOrderPatch $input,
        #[CurrentUser] User $user,
    ): Response
    {
        return WorkResponses::updated($this->commands->update($organisationId, $user->id, $workOrderId, $input));
    }

    #[Route('/{workOrderId}/transitions', name: 'transitionWorkOrder', methods: ['POST'])]
    public function transition(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $workOrderId,
        #[MapRequestPayload(acceptFormat: 'json')] WorkOrderTransition $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->commands->transition($organisationId, $user->id, $workOrderId, $input));
    }
}
