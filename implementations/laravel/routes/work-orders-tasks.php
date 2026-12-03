<?php

use App\Http\Controllers\TaskController;
use App\Http\Controllers\WorkOrderController;
use App\Http\Middleware\ReadWorkSnapshot;
use App\Http\Middleware\ResolveOrganisation;
use App\Http\Middleware\ResolveWorkTarget;
use App\Http\Middleware\WriteWorkTransaction;
use Illuminate\Support\Facades\Route;

Route::prefix('/organisations/{organisationId}')->where(['organisationId' => '.+'])->group(function (): void {
    Route::middleware([ReadWorkSnapshot::class, ResolveOrganisation::class, ResolveWorkTarget::class])->group(function (): void {
        Route::get('/work-orders', [WorkOrderController::class, 'index']);
        Route::get('/work-orders/{workOrderId}/tasks', [TaskController::class, 'index'])->where('workOrderId', '.+');
        Route::get('/work-orders/{workOrderId}', [WorkOrderController::class, 'show'])->where('workOrderId', '.+');
        Route::get('/tasks/{taskId}', [TaskController::class, 'show'])->where('taskId', '.+');
    });

    Route::middleware([ResolveOrganisation::class, WriteWorkTransaction::class, ResolveWorkTarget::class])->group(function (): void {
        Route::post('/work-orders', [WorkOrderController::class, 'store'])->name('createWorkOrder');
        Route::patch('/work-orders/{workOrderId}', [WorkOrderController::class, 'update'])
            ->where('workOrderId', '.+')->name('updateWorkOrder');
        Route::post('/work-orders/{workOrderId}/transitions', [WorkOrderController::class, 'transition'])
            ->where('workOrderId', '.+')->name('transitionWorkOrder');
        Route::post('/work-orders/{workOrderId}/tasks', [TaskController::class, 'store'])
            ->where('workOrderId', '.+')->name('createTask');
        Route::post('/tasks/{taskId}/transitions', [TaskController::class, 'transition'])
            ->where('taskId', '.+')->name('transitionTask');
        Route::patch('/tasks/{taskId}', [TaskController::class, 'update'])->where('taskId', '.+')->name('updateTask');
        Route::delete('/tasks/{taskId}', [TaskController::class, 'destroy'])->where('taskId', '.+');
    });
});
