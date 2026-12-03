<?php

namespace App\Http\Controllers;

use App\Actions\ManageWorkRecords;
use App\Http\Requests\Fields;
use App\Http\Requests\ManageCustomerRequest;
use App\Http\Resources\CustomerResource;
use App\Http\Resources\CustomerSummaryResource;
use App\Http\Responses\InvisibleCreateResponse;
use App\Models\Customer;
use App\Models\Membership;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;

final class CustomerController
{
    public function index(Request $request): JsonResponse
    {
        $parameters = WorkPages::parameters($request, [
            'q' => fn (string $value) => Fields::text(Fields::trim($value), 100),
        ]);
        $query = Customer::query()->visibleTo($request->attributes->get(Membership::class))
            ->select('id', 'name', 'state', 'version', 'created_at', 'updated_at');
        if (isset($parameters['q'])) {
            $query->matchingName(Fields::trim($parameters['q']));
        }

        return WorkPages::response($query, $parameters, CustomerSummaryResource::class);
    }

    public function show(Request $request): CustomerResource
    {
        $id = QueryParameters::pathId($request, 'customerId');
        $customer = Customer::query()->visibleTo($request->attributes->get(Membership::class))->findOrFail($id);
        QueryParameters::read($request);

        return new CustomerResource($customer);
    }

    public function store(ManageCustomerRequest $request, ManageWorkRecords $action): JsonResponse|Response
    {
        $actor = $request->attributes->get(Membership::class);
        $customer = $action->createCustomer($request->user(), $actor, $request->validated());
        if ($customer === null) {
            return new InvisibleCreateResponse;
        }

        return (new CustomerResource($customer))->response()->setStatusCode(201)
            ->header('Location', "/organisations/{$actor->organisation_id}/customers/{$customer->id}");
    }

    public function update(ManageCustomerRequest $request, ManageWorkRecords $action): CustomerResource
    {
        return new CustomerResource($action->updateCustomer(
            $request->user(), $request->attributes->get(Membership::class),
            $request->route('customerId'), $request->validated(),
        ));
    }
}
