<?php

namespace App\Http\Controllers;

use App\Actions\ManageWorkOrders;
use App\Http\Requests\Fields;
use App\Http\Requests\WorkOrderRequest;
use App\Http\Resources\WorkOrderResource;
use App\Http\Resources\WorkOrderSummaryResource;
use App\Http\Responses\InvisibleCreateResponse;
use App\Models\Membership;
use App\Models\WorkOrder;
use App\Support\BusinessClock;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;

final class WorkOrderController
{
    public function __construct(private readonly BusinessClock $clock)
    {
    }

    public function index(Request $request): JsonResponse
    {
        $boolean = fn (string $value) => Fields::enum($value, ['true', 'false']);
        $parameters = QueryParameters::read($request, WorkPages::pagination() + [
            'q' => fn (string $value) => Fields::text(Fields::trim($value), 100),
            'projectId' => Fields::id(...),
            'state' => fn (string $value) => Fields::enum($value, WorkOrder::STATES),
            'priority' => fn (string $value) => Fields::enum($value, WorkOrder::PRIORITIES),
            'ownerId' => Fields::id(...),
            'assigneeId' => Fields::id(...),
            'overdue' => $boolean,
            'includeArchived' => $boolean,
        ]);
        $actor = $request->attributes->get(Membership::class);
        $today = $this->today($actor);
        $query = WorkOrder::query()->visibleTo($actor)
            ->select('id', 'number', 'title', 'state', 'priority', 'due_date', 'project_id', 'owner_membership_id',
                'version', 'created_at', 'updated_at')
            ->with(['project:id,name', 'owner:id,user_id', 'owner.user:id,name'])
            ->orderByDesc('number');

        foreach (['projectId' => 'project_id', 'state' => 'state', 'priority' => 'priority', 'ownerId' => 'owner_membership_id'] as $filter => $column) {
            if (isset($parameters[$filter])) {
                $query->where($column, $parameters[$filter]);
            }
        }
        if (isset($parameters['assigneeId'])) {
            $query->whereHas('tasks', fn (Builder $tasks) => $tasks->where('organisation_id', $actor->organisation_id)
                ->where('assignee_membership_id', $parameters['assigneeId']));
        }
        if (($parameters['includeArchived'] ?? 'false') === 'false') {
            $query->whereHas('project', fn (Builder $project) => $project->where('state', 'active')
                ->whereHas('customer', fn (Builder $customer) => $customer->where('state', 'active')));
        }
        if (isset($parameters['overdue'])) {
            $overdue = fn (Builder $orders) => $orders->whereNotNull('due_date')->where('due_date', '<', $today)
                ->whereIn('state', WorkOrder::OPEN_STATES);
            if ($parameters['overdue'] === 'true') {
                $query->where($overdue);
            } else {
                $query->whereNot($overdue);
            }
        }
        if (isset($parameters['q'])) {
            $query->matchingSearch(Fields::trim($parameters['q']));
        }

        return WorkPages::page($query, $parameters,
            fn ($items) => $items->map(fn (WorkOrder $order) => new WorkOrderSummaryResource($order, $today)));
    }

    public function show(Request $request): WorkOrderResource
    {
        QueryParameters::read($request);

        return WorkOrderResource::detail(
            $request->attributes->get(WorkOrder::class),
            $this->today($request->attributes->get(Membership::class)),
        );
    }

    public function store(WorkOrderRequest $request, ManageWorkOrders $commands): JsonResponse|Response
    {
        $actor = $request->attributes->get(Membership::class);
        $order = $commands->create($actor, $request->validated());
        if (! $actor->role->grants('see_all_work') && $order->owner_membership_id !== (string) $actor->id) {
            return new InvisibleCreateResponse;
        }

        return WorkOrderResource::detail($order, $this->today($actor))->response()->setStatusCode(201)
            ->header('Location', "/organisations/{$actor->organisation_id}/work-orders/{$order->id}");
    }

    public function update(WorkOrderRequest $request, ManageWorkOrders $commands): WorkOrderResource|Response
    {
        $actor = $request->attributes->get(Membership::class);
        $order = $request->attributes->get(WorkOrder::class);
        $commands->update($actor, $order, $request->validated());
        if (! WorkOrder::query()->visibleTo($actor)->whereKey($order->id)->exists()) {
            return response()->noContent();
        }

        return WorkOrderResource::detail($order, $this->today($actor));
    }

    public function transition(WorkOrderRequest $request, ManageWorkOrders $commands): WorkOrderResource
    {
        $actor = $request->attributes->get(Membership::class);
        $order = $request->attributes->get(WorkOrder::class);
        $commands->transition($actor, $order, $request->validated());

        return WorkOrderResource::detail($order, $this->today($actor));
    }

    private function today(Membership $actor): string
    {
        return $this->clock->now()->setTimezone($actor->organisation->time_zone)->toDateString();
    }
}
