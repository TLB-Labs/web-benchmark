<?php

namespace App\Http\Middleware;

use App\Models\Membership;
use App\Support\MembershipWriteLocks;
use Closure;
use Illuminate\Http\Exceptions\HttpResponseException;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;
use Symfony\Component\HttpFoundation\Response;

final class WriteWorkTransaction
{
    public function handle(Request $request, Closure $next): Response
    {
        $actor = $request->attributes->get(Membership::class);

        try {
            return DB::transaction(function () use ($request, $next, $actor): Response {
                MembershipWriteLocks::organisation($actor->organisation_id);
                $request->attributes->set(
                    Membership::class,
                    Membership::activeFor($request->user(), (string) $actor->organisation_id),
                );
                $response = $next($request);
                // Laravel can render an exception within the middleware pipeline.
                // Roll back a failed command even if it already has a response.
                if ($response->getStatusCode() >= 400) {
                    throw new HttpResponseException($response);
                }

                return $response;
            });
        } catch (HttpResponseException $exception) {
            return $exception->getResponse();
        }
    }
}
