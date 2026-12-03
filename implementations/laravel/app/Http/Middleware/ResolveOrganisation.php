<?php

namespace App\Http\Middleware;

use App\Models\Membership;
use App\Support\Problem;
use Closure;
use Illuminate\Http\Request;

final class ResolveOrganisation
{
    public function handle(Request $request, Closure $next): mixed
    {
        $id = $request->route('organisationId');
        if (! preg_match('/\A[1-9][0-9]{0,18}\z/', $id)
            || (strlen($id) === 19 && strcmp($id, '9223372036854775807') > 0)) {
            throw new Problem('invalid_parameters', [Problem::field('path', 'organisationId', 'invalid_format')]);
        }

        $request->attributes->set(Membership::class, Membership::activeFor($request->user(), $id));

        return $next($request);
    }
}
