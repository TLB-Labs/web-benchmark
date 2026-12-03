<?php

namespace App\Http\Middleware;

use App\Models\Membership;
use App\Models\Role;
use App\Support\RecordId;
use Closure;
use Illuminate\Http\Request;

final class ResolveDirectoryTarget
{
    public function handle(Request $request, Closure $next): mixed
    {
        $actor = $request->attributes->get(Membership::class);

        if ($request->route('membershipId') !== null) {
            $id = RecordId::fromPath($request->route('membershipId'), 'membershipId');
            $target = Membership::where('organisation_id', $actor->organisation_id)
                ->with('role.permissions')->findOrFail($id);
        } else {
            $id = RecordId::fromPath($request->route('roleId'), 'roleId');
            $target = Role::where('organisation_id', $actor->organisation_id)
                ->with('permissions')->findOrFail($id);
        }
        $request->attributes->set(self::class, $target);

        return $next($request);
    }
}
