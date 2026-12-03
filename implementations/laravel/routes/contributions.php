<?php

use App\Http\Controllers\ActivityRecordController;
use App\Http\Controllers\AttachmentController;
use App\Http\Controllers\CommentController;
use App\Http\Controllers\DashboardController;
use App\Http\Controllers\NotificationController;
use App\Http\Middleware\ReadWorkSnapshot;
use App\Http\Middleware\ResolveContribution;
use App\Http\Middleware\ResolveOrganisation;
use App\Http\Middleware\WriteWorkTransaction;
use Illuminate\Support\Facades\Route;

Route::prefix('/organisations/{organisationId}')->where(['organisationId' => '.+'])->group(function (): void {
    Route::middleware([ReadWorkSnapshot::class, ResolveOrganisation::class])->group(function (): void {
        Route::get('/comments', [CommentController::class, 'index']);
        Route::get('/attachments', [AttachmentController::class, 'index']);
        Route::get('/attachments/{attachmentId}', [AttachmentController::class, 'show'])
            ->where('attachmentId', '.+')->middleware(ResolveContribution::class);
        Route::get('/activity-log', ActivityRecordController::class);
        Route::get('/dashboard', DashboardController::class);
        Route::get('/notifications', [NotificationController::class, 'index']);
    });

    Route::middleware(ResolveOrganisation::class)->group(function (): void {
        Route::post('/attachments', [AttachmentController::class, 'store']);
        Route::middleware(WriteWorkTransaction::class)->group(function (): void {
            Route::patch('/notifications', [NotificationController::class, 'markRead']);
            Route::patch('/notifications/{notificationId}', [NotificationController::class, 'markRead'])
                ->where('notificationId', '.+');
            Route::post('/comments', [CommentController::class, 'store'])->name('createComment');
            Route::middleware(ResolveContribution::class)->group(function (): void {
                Route::patch('/comments/{commentId}', [CommentController::class, 'update'])
                    ->where('commentId', '.+')->name('updateComment');
                Route::delete('/comments/{commentId}', [CommentController::class, 'destroy'])->where('commentId', '.+');
                Route::delete('/attachments/{attachmentId}', [AttachmentController::class, 'destroy'])
                    ->where('attachmentId', '.+');
            });
        });
    });
});
