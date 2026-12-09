<?php

namespace App\Http\Controllers;

use App\Actions\WorkChanges;
use App\Http\Requests\CommentRequest;
use App\Http\Resources\CommentResource;
use App\Models\Comment;
use App\Models\Contribution;
use App\Models\Membership;
use App\Models\Task;
use App\Support\ContributionPages;
use App\Support\Problem;
use App\Support\QueryParameters;
use App\Support\WorkParent;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Gate;
use Symfony\Component\HttpFoundation\Response;

final class CommentController
{
    public function index(Request $request): JsonResponse
    {
        return ContributionPages::response($request, Comment::class, CommentResource::class);
    }

    public function store(CommentRequest $request): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        $input = $request->validated();
        $type = WorkParent::from($input['parent']['type']);
        $parent = $type->resolveForWrite($actor, $input['parent']['id']);
        WorkParent::requireWritable($parent);

        $comment = new Comment;
        $comment->body = $input['body'];
        $changes = new WorkChanges($actor);
        $changes->addContribution($comment, $type, $parent);
        $task = $parent instanceof Task ? $parent : null;
        $order = $task?->workOrder ?? $parent;
        $assignees = $task !== null
            ? [$task->assignee_membership_id]
            : $order->tasks()->where('organisation_id', $actor->organisation_id)
                ->whereIn('state', Task::UNFINISHED)->distinct()->pluck('assignee_membership_id')->all();
        $changes->notify('comment_added', $comment, $order, $task, [$order->owner_membership_id, ...$assignees]);
        $changes->dispatchNotifications();

        return (new CommentResource($comment->load('member.user')))->response()->setStatusCode(201)
            ->header('Location', "/organisations/{$actor->organisation_id}/comments/{$comment->id}");
    }

    public function update(CommentRequest $request): CommentResource
    {
        $actor = $request->attributes->get(Membership::class);
        $comment = $request->attributes->get(Contribution::class);
        $parent = $request->attributes->get(WorkParent::class);
        $input = $request->validated();
        $changes = new WorkChanges($actor);
        $changes->checkVersion($comment, $input['version']);
        WorkParent::requireWritable($parent);

        $comment->body = $input['body'];
        if ($comment->isDirty('body')) {
            $changes->advance($comment);
            $changes->recordContribution('updated', $comment, $parent, [], []);
        }

        return new CommentResource($comment->load('member.user'));
    }

    public function destroy(Request $request): Response
    {
        $actor = $request->attributes->get(Membership::class);
        $comment = $request->attributes->get(Contribution::class);
        $parent = $request->attributes->get(WorkParent::class);
        Gate::authorize('delete', [$comment, $actor]);

        $parameters = QueryParameters::read($request, [
            'version' => fn (string $value) => QueryParameters::integer($value, 1, 2147483647),
        ]);
        if (! isset($parameters['version'])) {
            throw new Problem('invalid_parameters', [Problem::field('query', 'version', 'required')]);
        }

        $changes = new WorkChanges($actor);
        $changes->checkVersion($comment, (int) $parameters['version']);
        WorkParent::requireWritable($parent);
        $changes->deleteContribution($comment, $parent);

        return response()->noContent();
    }
}
