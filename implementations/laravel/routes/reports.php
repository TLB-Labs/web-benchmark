<?php

use App\Http\Controllers\ReportController;
use App\Http\Middleware\ReadWorkSnapshot;
use App\Http\Middleware\ResolveOrganisation;
use Illuminate\Support\Facades\Route;

Route::prefix('/organisations/{organisationId}/reports')->where(['organisationId' => '.+'])->group(function (): void {
    Route::post('/', [ReportController::class, 'store'])->middleware(ResolveOrganisation::class);
    Route::middleware([ReadWorkSnapshot::class, ResolveOrganisation::class])->group(function (): void {
        Route::get('/', [ReportController::class, 'index']);
        Route::get('/{reportId}/download', [ReportController::class, 'download'])->where('reportId', '.+');
        Route::get('/{reportId}', [ReportController::class, 'show'])->where('reportId', '.+');
    });
});
