<?php

namespace App\Http\Controllers;

use App\Actions\ManageMemberships;
use App\Http\Requests\MembershipRequest;
use App\Http\Resources\MembershipResource;
use App\Models\Membership;
use App\Support\DirectoryPage;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;
use Illuminate\Support\Facades\DB;

final class MembershipController
{
    public function index(Request $request, string $organisationId): JsonResponse
    {
        $parameters = DirectoryPage::parameters($request, [
            'state' => fn ($value) => MembershipRequest::state($value, allowInvited: true),
        ]);

        return DB::transaction(function () use ($request, $organisationId, $parameters): JsonResponse {
            DB::statement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');
            $actor = Membership::activeFor($request->user(), $organisationId);
            $withEmail = $actor->role->grants('manage_memberships');
            $query = Membership::where('organisation_id', $organisationId)->with(['role', 'user']);
            if (isset($parameters['state'])) {
                $query->where('state', $parameters['state']);
            }

            return response()->json(DirectoryPage::read($query, $parameters,
                fn (Membership $membership) => (new MembershipResource($membership, $withEmail))->resolve($request)));
        });
    }

    public function store(MembershipRequest $request, ManageMemberships $action, string $organisationId): JsonResponse
    {
        $membership = $action->create($request->user(), $organisationId, $request->validated());

        return (new MembershipResource($membership, true))->response($request)->setStatusCode(201)
            ->header('Location', "/organisations/{$organisationId}/memberships/{$membership->id}");
    }

    public function update(
        MembershipRequest $request, ManageMemberships $action, string $organisationId, string $membershipId,
    ): MembershipResource|Response {
        [$target, $visible, $withEmail] = $action->update(
            $request->user(), $organisationId, $membershipId, $request->validated(),
        );

        return $visible ? new MembershipResource($target, $withEmail) : response()->noContent();
    }
}
