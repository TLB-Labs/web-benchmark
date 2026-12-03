<?php

use App\Http\Controllers\CustomerController;
use App\Http\Controllers\ProjectController;
use App\Http\Middleware\ReadWorkSnapshot;
use App\Http\Middleware\ResolveOrganisation;
use Illuminate\Support\Facades\Route;

Route::prefix('/organisations/{organisationId}')->where(['organisationId' => '.+'])->group(function (): void {
    Route::middleware([ReadWorkSnapshot::class, ResolveOrganisation::class])->group(function (): void {
        Route::get('/customers', [CustomerController::class, 'index']);
        Route::get('/customers/{customerId}', [CustomerController::class, 'show'])->where('customerId', '.+');
        Route::get('/projects', [ProjectController::class, 'index']);
        Route::get('/projects/{projectId}', [ProjectController::class, 'show'])->where('projectId', '.+');
    });

    Route::middleware(ResolveOrganisation::class)->group(function (): void {
        Route::post('/customers', [CustomerController::class, 'store']);
        Route::patch('/customers/{customerId}', [CustomerController::class, 'update'])->where('customerId', '.+');
        Route::post('/projects', [ProjectController::class, 'store']);
        Route::patch('/projects/{projectId}', [ProjectController::class, 'update'])->where('projectId', '.+');
    });
});
