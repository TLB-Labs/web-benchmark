<?php

namespace App\Http\Controllers;

use App\Actions\ManageTasks;
use App\Http\Requests\TaskRequest;
use App\Http\Resources\TaskResource;
use App\Models\Membership;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\Problem;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;
use Illuminate\Support\Facades\Gate;

final class TaskController
{
    public function index(Request $request): JsonResponse
    {
        $order = $request->attributes->get(WorkOrder::class);
        $parameters = QueryParameters::read($request, WorkPages::pagination());
        $query = Task::query()->where('organisation_id', $order->organisation_id)
            ->where('work_order_id', $order->id)->inTaskOrder()->with('assignee.user:id,name');

        return WorkPages::page($query, $parameters, TaskResource::collection(...));
    }

    public function show(Request $request): TaskResource
    {
        QueryParameters::read($request);

        return new TaskResource($request->attributes->get(Task::class)->load('assignee.user:id,name'));
    }

    public function store(TaskRequest $request, ManageTasks $commands): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        $task = $commands->create($actor, $request->attributes->get(WorkOrder::class), $request->changes());

        return (new TaskResource($task->load('assignee.user:id,name')))->response()->setStatusCode(201)
            ->header('Location', "/organisations/{$actor->organisation_id}/tasks/{$task->id}");
    }

    public function update(TaskRequest $request, ManageTasks $commands): TaskResource|Response
    {
        $actor = $request->attributes->get(Membership::class);
        $task = $request->attributes->get(Task::class);
        $commands->update($actor, $task, $request->changes());
        if (! WorkOrder::query()->visibleTo($actor)->whereKey($task->work_order_id)->exists()) {
            return response()->noContent();
        }

        return new TaskResource($task->load('assignee.user:id,name'));
    }

    public function destroy(Request $request, ManageTasks $commands): Response
    {
        $actor = $request->attributes->get(Membership::class);
        Gate::authorize('manage', [$request->attributes->get(WorkOrder::class), $actor]);
        $parameters = QueryParameters::read($request, [
            'version' => fn (string $value) => QueryParameters::integer($value, 1, 2147483647),
        ]);
        if (! isset($parameters['version'])) {
            throw new Problem('invalid_parameters', [Problem::field('query', 'version', 'required')]);
        }
        $commands->delete($actor, $request->attributes->get(Task::class), (int) $parameters['version']);

        return response()->noContent();
    }

    public function transition(TaskRequest $request, ManageTasks $commands): TaskResource
    {
        $task = $request->attributes->get(Task::class);
        $commands->transition($request->attributes->get(Membership::class), $task, $request->validated());

        return new TaskResource($task->load('assignee.user:id,name'));
    }
}
