<?php

namespace App\Http\Middleware;

use App\Models\Attachment;
use App\Models\Comment;
use App\Models\Contribution;
use App\Models\Membership;
use App\Support\QueryParameters;
use App\Support\WorkParent;
use Closure;
use Illuminate\Http\Request;

final class ResolveContribution
{
    public function handle(Request $request, Closure $next): mixed
    {
        $actor = $request->attributes->get(Membership::class);
        $isComment = $request->route('commentId') !== null;
        $model = $isComment ? Comment::class : Attachment::class;
        $id = QueryParameters::pathId($request, $isComment ? 'commentId' : 'attachmentId');
        $query = $model::query()->where('organisation_id', $actor->organisation_id);
        $record = (clone $query)->findOrFail($id);
        $type = $record->parentType();
        $parentId = $record->parentReference()['id'];
        if ($request->isMethodSafe()) {
            $parent = $type->resolve($actor, $parentId);
        } else {
            $parent = $type->resolveForWrite($actor, $parentId);
            $record = $query->lockForUpdate()->findOrFail($id);
        }

        $request->attributes->set(Contribution::class, $record);
        $request->attributes->set(WorkParent::class, $parent);

        return $next($request);
    }
}
