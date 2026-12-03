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
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->customers($id, $user->id, $request));
    }

    #[Route('', name: 'createCustomer', methods: ['POST'])]
    public function create(string $organisationId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $body = $this->commands->createCustomer($id, $user->id, $request);

        return $this->responses->created($body, 'getCustomer', 'customerId', $id);
    }

    #[Route('/{customerId}', name: 'getCustomer', methods: ['GET'])]
    public function get(string $organisationId, string $customerId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return new JsonResponse($this->read->customer($id, $user->id, $customerId, $request));
    }

    #[Route('/{customerId}', name: 'updateCustomer', methods: ['PATCH'])]
    public function update(string $organisationId, string $customerId, Request $request, #[CurrentUser] User $user): Response
    {
        $id = Parameters::pathId($organisationId, 'organisationId');

        return WorkResponses::updated($this->commands->updateCustomer($id, $user->id, $customerId, $request));
    }
}
