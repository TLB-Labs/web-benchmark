<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\CustomerInput;
use App\Http\Payload\CustomerPatch;
use App\Http\Payload\CustomerQuery;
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

#[Route('/organisations/{organisationId}/customers')]
final readonly class CustomerController
{
    public function __construct(
        private WorkRead $read,
        private HierarchyCommands $commands,
        private WorkResponses $responses,
    ) {
    }

    #[Route('', name: 'listCustomers', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] CustomerQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->customers($organisationId, $user->id, $input));
    }

    #[Route('', name: 'createCustomer', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] CustomerInput $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $body = $this->commands->createCustomer($organisationId, $user->id, $input);

        return $this->responses->created($body, 'getCustomer', 'customerId', $organisationId);
    }

    #[Route('/{customerId}', name: 'getCustomer', methods: ['GET'])]
    public function get(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $customerId,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->read->customer($organisationId, $user->id, $customerId));
    }

    #[Route('/{customerId}', name: 'updateCustomer', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $customerId,
        #[MapRequestPayload(acceptFormat: 'json')] CustomerPatch $input,
        #[CurrentUser] User $user,
    ): Response
    {
        return WorkResponses::updated($this->commands->updateCustomer($organisationId, $user->id, $customerId, $input));
    }
}
