<?php

namespace App\Http\Middleware;

use App\Models\Membership;
use App\Support\RecordId;
use Closure;
use Illuminate\Http\Request;

final class ResolveOrganisation
{
    public function handle(Request $request, Closure $next): mixed
    {
        $id = RecordId::fromPath($request->route('organisationId'), 'organisationId');

        $request->attributes->set(Membership::class, Membership::activeFor($request->user(), $id));

        return $next($request);
    }
}
