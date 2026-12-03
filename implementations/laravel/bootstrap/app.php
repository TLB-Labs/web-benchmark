<?php

use App\Support\Problem;
use Illuminate\Auth\Access\AuthorizationException;
use Illuminate\Auth\AuthenticationException;
use Illuminate\Foundation\Application;
use Illuminate\Foundation\Configuration\Exceptions;
use Illuminate\Foundation\Configuration\Middleware;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Log;
use Symfony\Component\HttpKernel\Exception\HttpException;

return Application::configure(basePath: dirname(__DIR__))
    ->withRouting(api: __DIR__.'/../routes/api.php', apiPrefix: '')
    ->withMiddleware(function (Middleware $middleware): void {
        $middleware->trimStrings(except: [fn () => true]);
        $middleware->convertEmptyStringsToNull(except: [fn () => true]);
        $middleware->redirectGuestsTo(fn () => throw new Problem('unauthenticated'));
    })
    ->withExceptions(function (Exceptions $exceptions): void {
        // Exception messages and SQL bindings can contain credentials or request data.
        $exceptions->report(function (Throwable $error): bool {
            Log::error('Request failed', [
                'exception' => $error::class,
                'request_id' => request()->header('X-Request-ID'),
            ]);

            return false;
        });
        $exceptions->dontReport([Problem::class]);
        $exceptions->shouldRenderJsonWhen(fn () => true);
        $exceptions->render(function (Throwable $error, Request $request) {
            if ($error instanceof Problem) {
                return $error->response();
            }

            $code = $error instanceof PDOException ? (string) $error->getCode() : '';
            $problem = match (true) {
                $error instanceof AuthenticationException => 'unauthenticated',
                $error instanceof AuthorizationException => 'forbidden',
                $error instanceof HttpException && $error->getStatusCode() === 403 => 'forbidden',
                $error instanceof HttpException && $error->getStatusCode() === 404 => 'not_found',
                str_starts_with($code, '08'), in_array($code, ['53300', '57P01', '57P02', '57P03'], true)
                    => 'service_unavailable',
                default => 'internal_error',
            };

            return (new Problem($problem))->response();
        });
    })->create();
