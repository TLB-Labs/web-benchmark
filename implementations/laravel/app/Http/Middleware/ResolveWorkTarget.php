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
            $tasks = Task::query()->visibleTo($actor);
            if ($request->isMethodSafe()) {
                $task = $tasks->with('workOrder')->findOrFail($id);
            } else {
                // Every task mutation locks the order before reading the current task.
                $orderId = $tasks->findOrFail($id, ['work_order_id'])->work_order_id;
                $order = WorkOrder::findForWrite($actor, $orderId);
                $task = $order->tasks()->where('organisation_id', $actor->organisation_id)->findOrFail($id);
                $task->setRelation('workOrder', $order);
            }
            $request->attributes->set(Task::class, $task);
            $request->attributes->set(WorkOrder::class, $task->workOrder);
        } elseif ($request->route('workOrderId') !== null) {
            $id = QueryParameters::pathId($request, 'workOrderId');
            $order = $request->isMethodSafe()
                ? WorkOrder::query()->visibleTo($actor)->findOrFail($id)
                : WorkOrder::findForWrite($actor, $id);
            $request->attributes->set(WorkOrder::class, $order);
        }

        return $next($request);
    }
}
