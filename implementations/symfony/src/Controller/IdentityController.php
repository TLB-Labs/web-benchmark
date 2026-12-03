<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\DirectoryRead;
use App\Entity\User;
use App\Http\Input;
use App\Http\Parameters;
use App\Http\Payload\Credentials;
use App\Http\Payload\Registration;
use App\Http\Representation;
use App\Identity\RegistrationService;
use App\Identity\Sessions;
use App\Security\BearerTokenExtractor;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

final class IdentityController
{
    #[Route('/register', name: 'register', methods: ['POST'])]
    public function register(Request $request, Input $input, RegistrationService $registration): JsonResponse
    {
        Parameters::query($request);
        $user = $registration->register($input->read($request, Registration::class));

        return new JsonResponse(['user' => Representation::user($user)], 201);
    }

    #[Route('/session', name: 'createSession', methods: ['POST'])]
    public function createSession(Request $request, Input $input, Sessions $sessions): JsonResponse
    {
        Parameters::query($request);

        return new JsonResponse($sessions->create($input->read($request, Credentials::class)));
    }

    #[Route('/session', name: 'deleteSession', methods: ['DELETE'])]
    public function deleteSession(
        Request $request,
        #[CurrentUser] User $user,
        BearerTokenExtractor $bearer,
        Sessions $sessions,
    ): Response {
        Parameters::query($request);
        $sessions->revoke($user, $bearer->extractAccessToken($request));

        return new Response(status: 204);
    }

    #[Route('/me', name: 'getMe', methods: ['GET'])]
    public function me(Request $request, #[CurrentUser] User $user): JsonResponse
    {
        Parameters::query($request);

        return new JsonResponse(Representation::user($user));
    }

    #[Route('/me/memberships', name: 'listMyMemberships', methods: ['GET'])]
    public function memberships(Request $request, #[CurrentUser] User $user, DirectoryRead $directory): JsonResponse
    {
        return new JsonResponse($directory->myMemberships($user->id, $request));
    }
}
