<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Entity\User;
use App\Http\Payload\Credentials;
use App\Http\Payload\MembershipQuery;
use App\Http\Payload\Registration;
use App\Http\Representation;
use App\Identity\RegistrationService;
use App\Identity\Sessions;
use App\Security\BearerTokenExtractor;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

final class IdentityController
{
    #[Route('/register', name: 'register', methods: ['POST'])]
    public function register(#[MapRequestPayload(acceptFormat: 'json')] Registration $input, RegistrationService $registration): JsonResponse
    {
        $user = $registration->register($input);

        return new JsonResponse(['user' => Representation::user($user)], 201);
    }

    #[Route('/session', name: 'createSession', methods: ['POST'])]
    public function createSession(#[MapRequestPayload(acceptFormat: 'json')] Credentials $input, Sessions $sessions): JsonResponse
    {
        return new JsonResponse($sessions->create($input));
    }

    #[Route('/session', name: 'deleteSession', methods: ['DELETE'])]
    public function deleteSession(
        Request $request,
        #[CurrentUser] User $user,
        BearerTokenExtractor $bearer,
        Sessions $sessions,
    ): Response {

        $sessions->revoke($user, $bearer->extractAccessToken($request));

        return new Response(status: 204);
    }

    #[Route('/me', name: 'getMe', methods: ['GET'])]
    public function me(#[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse(Representation::user($user));
    }

    #[Route('/me/memberships', name: 'listMyMemberships', methods: ['GET'])]
    public function memberships(
        #[MapQueryString(validationFailedStatusCode: 400)] MembershipQuery $input,
        #[CurrentUser] User $user,
        DirectoryRead $directory,
    ): JsonResponse
    {
        return new JsonResponse($directory->myMemberships($user->id, $input));
    }
}
