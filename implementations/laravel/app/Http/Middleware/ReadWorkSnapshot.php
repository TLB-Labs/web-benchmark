<?php

namespace App\Http\Middleware;

use Closure;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;

final class ReadWorkSnapshot
{
    public function handle(Request $request, Closure $next): mixed
    {
        return DB::transaction(function () use ($request, $next): mixed {
            DB::statement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');

            return $next($request);
        });
    }
}
