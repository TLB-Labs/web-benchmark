<?php

namespace App\Http\Controllers;

use App\Actions\UpdateOrganisation;
use App\Http\Requests\UpdateOrganisationRequest;
use App\Http\Resources\OrganisationResource;
use App\Models\Membership;
use App\Support\QueryParameters;
use Illuminate\Http\Request;

final class OrganisationController
{
    public function show(Request $request): OrganisationResource
    {
        QueryParameters::read($request);

        return new OrganisationResource($request->attributes->get(Membership::class)->organisation);
    }

    public function update(UpdateOrganisationRequest $request, UpdateOrganisation $action): OrganisationResource
    {
        return new OrganisationResource($action->update(
            $request->user(), $request->attributes->get(Membership::class), $request->validated(),
        ));
    }
}
