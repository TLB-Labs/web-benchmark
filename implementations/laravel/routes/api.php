<?php

use App\Http\Controllers\MeController;
use App\Http\Controllers\OrganisationController;
use App\Http\Controllers\RegistrationController;
use App\Http\Controllers\SessionController;
use App\Http\Middleware\ResolveOrganisation;
use App\Support\Readiness;
use Illuminate\Support\Facades\Route;

Route::get('/_bench/live', fn () => response()->noContent());
Route::get('/_bench/ready', function (Readiness $readiness) {
    $readiness->check();

    return response()->noContent();
});

Route::post('/register', RegistrationController::class);
Route::post('/session', [SessionController::class, 'store']);
Route::middleware('auth:sanctum')->group(function (): void {
    Route::delete('/session', [SessionController::class, 'destroy']);
    Route::get('/me', [MeController::class, 'show']);
    Route::get('/me/memberships', [MeController::class, 'memberships']);
    require __DIR__.'/customers-projects.php';

    Route::middleware(ResolveOrganisation::class)->group(function (): void {
        // Keep specific organisation routes above these terminal routes.
        // Laravel decodes the full path, so allow an encoded slash to reach ID validation.
        Route::get('/organisations/{organisationId}', [OrganisationController::class, 'show'])
            ->where('organisationId', '.+');
        Route::patch('/organisations/{organisationId}', [OrganisationController::class, 'update'])
            ->where('organisationId', '.+');
    });
});
