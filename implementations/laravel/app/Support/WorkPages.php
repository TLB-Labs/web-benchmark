<?php

namespace App\Support;

use App\Http\Requests\Fields;
use Closure;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;

final class WorkPages
{
    public static function parameters(Request $request, array $filters): array
    {
        return QueryParameters::read($request, self::pagination() + [
            'state' => fn (string $value) => $value === 'all' ? null : Fields::archiveState($value),
        ] + $filters);
    }

    public static function response(Builder $query, array $parameters, string $resource): JsonResponse
    {
        $state = $parameters['state'] ?? 'active';
        if ($state !== 'all') {
            $query->where('state', $state);
        }

        return self::page($query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"'), $parameters, $resource::collection(...));
    }

    public static function pagination(): array
    {
        return [
            'offset' => fn (string $value) => QueryParameters::integer($value, 0, 2147483647),
            'limit' => fn (string $value) => QueryParameters::integer($value, 1, 100),
        ];
    }

    public static function page(Builder $query, array $parameters, Closure $represent, ?int $total = null): JsonResponse
    {
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        $total ??= $query->count();
        $items = $query->offset($offset)->limit($limit)->get();

        return response()->json([
            'items' => $represent($items), 'offset' => $offset, 'limit' => $limit, 'total' => $total,
        ]);
    }
}
