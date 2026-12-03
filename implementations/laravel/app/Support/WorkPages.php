<?php

namespace App\Support;

use App\Http\Requests\Fields;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;

final class WorkPages
{
    public static function parameters(Request $request, array $filters): array
    {
        return QueryParameters::read($request, [
            'offset' => fn (string $value) => QueryParameters::integer($value, 0, 2147483647),
            'limit' => fn (string $value) => QueryParameters::integer($value, 1, 100),
            'state' => fn (string $value) => $value === 'all' ? null : Fields::archiveState($value),
        ] + $filters);
    }

    public static function response(Builder $query, array $parameters, string $resource): JsonResponse
    {
        $state = $parameters['state'] ?? 'active';
        if ($state !== 'all') {
            $query->where('state', $state);
        }

        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        $total = $query->count();
        $items = $query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"')
            ->offset($offset)->limit($limit)->get();

        return response()->json([
            'items' => $resource::collection($items), 'offset' => $offset, 'limit' => $limit, 'total' => $total,
        ]);
    }
}
