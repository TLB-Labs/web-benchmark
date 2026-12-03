<?php

namespace App\Http\Controllers;

use App\Http\Resources\MyMembershipResource;
use App\Http\Resources\UserResource;
use App\Support\QueryParameters;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;

final class MeController
{
    public function show(Request $request): UserResource
    {
        QueryParameters::read($request);

        return new UserResource($request->user());
    }

    public function memberships(Request $request): JsonResponse
    {
        $parameters = QueryParameters::read($request, [
            'offset' => fn ($value) => QueryParameters::integer($value, 0, 2147483647),
            'limit' => fn ($value) => QueryParameters::integer($value, 1, 100),
            'state' => fn ($value) => in_array($value, ['active', 'invited', 'suspended'], true)
                ? null : 'invalid_value',
        ]);
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);

        return DB::transaction(function () use ($request, $parameters, $offset, $limit): JsonResponse {
            DB::statement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');
            $query = $request->user()->memberships()->with(['organisation', 'role.permissions']);
            if (isset($parameters['state'])) {
                $query->where('state', $parameters['state']);
            }
            $total = $query->count();
            $items = $query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"')
                ->offset($offset)->limit($limit)->get();

            return response()->json([
                'items' => MyMembershipResource::collection($items),
                'offset' => $offset, 'limit' => $limit, 'total' => $total,
            ]);
        });
    }
}
