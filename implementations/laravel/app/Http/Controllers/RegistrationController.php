<?php

namespace App\Http\Controllers;

use App\Actions\RegisterUser;
use App\Http\Requests\RegisterRequest;
use App\Http\Resources\UserResource;
use Illuminate\Http\JsonResponse;

final class RegistrationController
{
    public function __invoke(RegisterRequest $request, RegisterUser $registration): JsonResponse
    {
        $user = $registration->register($request->validated());

        return response()->json(['user' => new UserResource($user)], 201);
    }
}
