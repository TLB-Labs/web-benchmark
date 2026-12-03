<?php

namespace App\Support;

use Closure;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\Request;

final class DirectoryPage
{
    public static function parameters(Request $request, array $filters = []): array
    {
        return QueryParameters::read($request, [
            'offset' => fn ($value) => QueryParameters::integer($value, 0, 2147483647),
            'limit' => fn ($value) => QueryParameters::integer($value, 1, 100),
        ] + $filters);
    }

    public static function read(Builder $query, array $parameters, Closure $resource): array
    {
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        $total = $query->count();
        $items = $query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"')
            ->offset($offset)->limit($limit)->get()->map($resource)->all();

        return compact('items', 'offset', 'limit', 'total');
    }
}
