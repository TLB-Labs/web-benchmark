<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Entity\User;
use App\Http\Payload\Credentials;
use App\Http\Payload\Registration;
use App\Http\QueryShape;
use App\Http\Representation;
use App\Http\RequestMapping;
use App\Identity\RegistrationService;
use App\Identity\Sessions;
use App\Security\BearerTokenExtractor;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

final class IdentityController
{
    #[Route('/register', name: 'register', methods: ['POST'])]
    public function register(Request $request, RequestMapping $mapping, RegistrationService $registration): JsonResponse
    {
        QueryShape::check($request);
        $user = $registration->register($mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] Registration $input) => $input));

        return new JsonResponse(['user' => Representation::user($user)], 201);
    }

    #[Route('/session', name: 'createSession', methods: ['POST'])]
    public function createSession(Request $request, RequestMapping $mapping, Sessions $sessions): JsonResponse
    {
        QueryShape::check($request);

        return new JsonResponse($sessions->create($mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] Credentials $input) => $input)));
    }

    #[Route('/session', name: 'deleteSession', methods: ['DELETE'])]
    public function deleteSession(
        Request $request,
        #[CurrentUser] User $user,
        BearerTokenExtractor $bearer,
        Sessions $sessions,
    ): Response {
        QueryShape::check($request);
        $sessions->revoke($user, $bearer->extractAccessToken($request));

        return new Response(status: 204);
    }

    #[Route('/me', name: 'getMe', methods: ['GET'])]
    public function me(Request $request, #[CurrentUser] User $user): JsonResponse
    {
        QueryShape::check($request);

        return new JsonResponse(Representation::user($user));
    }

    #[Route('/me/memberships', name: 'listMyMemberships', methods: ['GET'])]
    public function memberships(Request $request, #[CurrentUser] User $user, DirectoryRead $directory): JsonResponse
    {
        return new JsonResponse($directory->myMemberships($user->id, $request));
    }
}
