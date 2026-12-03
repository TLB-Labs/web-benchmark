<?php

namespace App\Http\Controllers;

use App\Http\Resources\RecordResource;
use App\Models\Customer;
use App\Models\Membership;
use App\Models\Project;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\BusinessClock;
use App\Support\QueryParameters;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;

final class DashboardController
{
    public function __invoke(Request $request, BusinessClock $clock): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        QueryParameters::read($request);
        $asOf = $clock->now();
        $today = $asOf->setTimezone($actor->organisation->time_zone)->toDateString();

        $customers = Customer::query()->visibleTo($actor)->where('state', 'active');
        $projects = Project::query()->visibleTo($actor)->where('state', 'active')
            ->whereIn('customer_id', (clone $customers)->select('id'));
        $orders = WorkOrder::query()->visibleTo($actor)->whereIn('project_id', (clone $projects)->select('id'));
        $tasks = Task::query()->where('organisation_id', $actor->organisation_id)
            ->whereIn('work_order_id', (clone $orders)->select('id'));

        $orderCounts = (clone $orders)->groupBy('state')->select('state')->selectRaw('count(*) AS total')
            ->selectRaw('count(*) FILTER (WHERE due_date < ?) AS due', [$today])->toBase()->get()->keyBy('state');
        $taskCounts = $tasks->groupBy('state')->selectRaw('state, count(*) AS total')->pluck('total', 'state');

        return response()->json([
            'asOf' => RecordResource::instant($asOf),
            'activeCustomerCount' => $customers->count(),
            'activeProjectCount' => $projects->count(),
            'workOrderCountsByState' => $orderCounts->map->total->all() + array_fill_keys(WorkOrder::STATES, 0),
            'taskCountsByState' => $taskCounts->all() + array_fill_keys([...Task::UNFINISHED, 'done', 'cancelled'], 0),
            'overdueWorkOrderCount' => $orderCounts->only(WorkOrder::OPEN_STATES)->sum('due'),
        ]);
    }
}
