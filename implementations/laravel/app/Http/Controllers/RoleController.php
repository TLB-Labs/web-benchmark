<?php

namespace App\Http\Controllers;

use App\Actions\ManageRoles;
use App\Http\Middleware\ResolveDirectoryTarget;
use App\Http\Requests\RoleRequest;
use App\Http\Resources\RoleResource;
use App\Models\Membership;
use App\Models\Role;
use App\Support\DirectoryPage;
use App\Support\Problem;
use App\Support\QueryParameters;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class RoleController
{
    public function index(Request $request, string $organisationId): JsonResponse
    {
        $parameters = DirectoryPage::parameters($request);

        return DB::transaction(function () use ($request, $organisationId, $parameters): JsonResponse {
            DB::statement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');
            Membership::activeFor($request->user(), $organisationId);
            $query = Role::where('organisation_id', $organisationId)->with('permissions');

            return response()->json(DirectoryPage::read($query, $parameters,
                fn (Role $role) => (new RoleResource($role))->resolve($request)));
        });
    }

    public function store(RoleRequest $request, ManageRoles $action, string $organisationId): JsonResponse
    {
        $role = $action->create($request->user(), $organisationId, $request->validated());

        return (new RoleResource($role))->response($request)->setStatusCode(201)
            ->header('Location', "/organisations/{$organisationId}/roles/{$role->id}");
    }

    public function update(RoleRequest $request, ManageRoles $action, string $organisationId, string $roleId): RoleResource
    {
        return new RoleResource($action->update($request->user(), $organisationId, $roleId, $request->validated()));
    }

    public function destroy(Request $request, ManageRoles $action, string $organisationId, string $roleId): Response
    {
        $actor = $request->attributes->get(Membership::class);
        $target = $request->attributes->get(ResolveDirectoryTarget::class);
        Gate::forUser($request->user())->authorize('delete', [$target, $actor]);
        $parameters = QueryParameters::read($request, [
            'version' => fn ($value) => QueryParameters::integer($value, 1, 2147483647),
        ]);
        if (! isset($parameters['version'])) {
            throw new Problem('invalid_parameters', [Problem::field('query', 'version', 'required')]);
        }

        $action->delete($request->user(), $organisationId, $roleId, (int) $parameters['version']);

        return response()->noContent();
    }
}
