<?php

namespace App\Http\Middleware;

use App\Models\Membership;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\QueryParameters;
use Closure;
use Illuminate\Http\Request;

final class ResolveWorkTarget
{
    public function handle(Request $request, Closure $next): mixed
    {
        $actor = $request->attributes->get(Membership::class);
        if ($request->route('taskId') !== null) {
            $id = QueryParameters::pathId($request, 'taskId');
            $task = Task::query()->visibleTo($actor)->with('workOrder')->findOrFail($id);
            $request->attributes->set(Task::class, $task);
            $request->attributes->set(WorkOrder::class, $task->workOrder);
        } elseif ($request->route('workOrderId') !== null) {
            $id = QueryParameters::pathId($request, 'workOrderId');
            $request->attributes->set(WorkOrder::class, WorkOrder::query()->visibleTo($actor)->findOrFail($id));
        }

        return $next($request);
    }
}
