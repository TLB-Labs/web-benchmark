<?php

namespace App\Http\Controllers;

use App\Http\Requests\Fields;
use App\Http\Resources\ActivityRecordResource;
use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Support\Problem;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;

final class ActivityRecordController
{
    public function __invoke(Request $request): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        if (! $actor->role->grants('see_activity_log')) {
            throw new Problem('forbidden');
        }

        $parameters = QueryParameters::read($request, WorkPages::pagination() + [
            'recordType' => fn (string $value) => Fields::enum($value, ActivityRecord::TYPES),
            'recordId' => Fields::id(...),
        ]);
        if (isset($parameters['recordId']) && ! isset($parameters['recordType'])) {
            throw new Problem('invalid_parameters', [Problem::field('query', 'recordId', 'invalid_combination')]);
        }

        $query = ActivityRecord::query()->where('organisation_id', $actor->organisation_id);
        foreach (['recordType' => 'record_type', 'recordId' => 'record_id'] as $parameter => $column) {
            if (isset($parameters[$parameter])) {
                $query->where($column, $parameters[$parameter]);
            }
        }

        $branches = ActivityRecord::visibilityBranches($actor);
        $total = array_sum(array_map(fn ($branch) => $branch(clone $query)->count(), $branches));
        $query->where(function (Builder $visible) use ($branches): void {
            foreach ($branches as $branch) {
                $visible->orWhere($branch);
            }
        })->with('actor.user');

        return WorkPages::page(
            $query->orderByDesc('occurred_at')->orderByRaw('id::text COLLATE "C"'),
            $parameters,
            ActivityRecordResource::collection(...),
            $total,
        );
    }
}
