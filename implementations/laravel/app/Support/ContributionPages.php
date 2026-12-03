<?php

namespace App\Support;

use App\Http\Requests\Fields;
use App\Models\Membership;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;

final class ContributionPages
{
    public static function response(Request $request, string $model, string $resource): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        $parentFields = [
            'parentType' => fn (string $value) => Fields::enum($value, $model::PARENTS),
            'parentId' => Fields::id(...),
        ];

        $parent = QueryParameters::read($request, $parentFields, onlyAllowed: true);
        $missing = array_diff_key($parentFields, $parent);
        if ($missing) {
            throw new Problem('invalid_parameters', array_map(
                fn ($field) => Problem::field('query', $field, 'required'),
                array_keys($missing),
            ));
        }
        $type = WorkParent::from($parent['parentType']);
        $type->resolve($actor, $parent['parentId']);

        $parameters = QueryParameters::read($request, $parentFields + WorkPages::pagination());
        $query = $model::query()->where('organisation_id', $actor->organisation_id)
            ->where($type->column(), $parent['parentId'])->with('member.user')
            ->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"');

        return WorkPages::page($query, $parameters, $resource::collection(...));
    }
}
