<?php

namespace App\Http\Controllers;

use App\Http\Requests\SessionRequest;
use App\Http\Resources\RecordResource;
use App\Models\User;
use App\Support\Problem;
use App\Support\QueryParameters;
use Carbon\CarbonImmutable;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;
use Illuminate\Support\Facades\Hash;

final class SessionController
{
    // A cost-12 hash of a discarded random value for the unknown-user check.
    private const DUMMY_HASH = '$2y$12$CDmY14Pkzb9xQGzoMDveJOY3HKTMC7VOdSjxaQYM.k1O6J9jKZPLy';

    public function store(SessionRequest $request): JsonResponse
    {
        $input = $request->validated();
        $user = User::whereRaw('lower(btrim(email) COLLATE "C") = ?', [$input['email']])->first();
        $hash = $user?->password_hash ?? self::DUMMY_HASH;
        if (str_starts_with($hash, '$2b$12$')) {
            // PHP bcrypt's algorithm identifier recognizes $2y$. For modern
            // portable $2b$ hashes the bcrypt calculation is identical.
            $hash = '$2y$'.substr($hash, 4);
        }
        if (! Hash::check($input['password'], $hash) || $user === null) {
            throw new Problem('invalid_credentials');
        }

        $plain = rtrim(strtr(base64_encode(random_bytes(32)), '+/', '-_'), '=');
        $issued = CarbonImmutable::now('UTC');
        $expires = $issued->addHours(24);
        $user->tokens()->create([
            'digest' => hash('sha256', $plain), 'issued_at' => $issued, 'expires_at' => $expires,
        ]);

        return response()->json([
            'accessToken' => $plain, 'tokenType' => 'Bearer', 'expiresAt' => RecordResource::instant($expires),
        ]);
    }

    public function destroy(Request $request): Response
    {
        QueryParameters::read($request);
        $request->user()->currentAccessToken()->delete();

        return response()->noContent();
    }
}
