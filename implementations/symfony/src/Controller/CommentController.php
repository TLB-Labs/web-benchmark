<?php

declare(strict_types=1);

namespace App\Controller;

use App\Contribution\Contributions;
use App\Contribution\Parents;
use App\Entity\Comment;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Task;
use App\Entity\User;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\CommentInput;
use App\Http\Payload\CommentPatch;
use App\Http\Payload\CommentQuery;
use App\Http\Payload\VersionQuery;
use App\Http\Problem;
use App\Notification\NotifyWork;
use App\Security\OrganisationPermissions;
use App\Work\WorkContext;
use App\Work\WorkMutation;
use App\Work\WorkRepository;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/comments')]
final readonly class CommentController
{
    public function __construct(
        private WorkContext $context,
        private Contributions $contributions,
        private Parents $parents,
        private OrganisationPermissions $permissions,
        private WorkRepository $work,
        private NotifyWork $notifications,
    ) {
    }

    #[Route('', name: 'listComments', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] CommentQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->context->read($organisationId, $user->id,
            fn (Membership $actor) => $this->contributions->page($actor, $input, Comment::class)));
    }

    #[Route('', name: 'createComment', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapRequestPayload(acceptFormat: 'json')] CommentInput $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        $body = $this->context->write($organisationId, $user->id, function (Membership $actor) use ($input): array {
            $this->permissions->require($actor, PermissionName::Contribute);

            $parent = $this->parents->resolve($actor, $input->parent->type, (int) $input->parent->id, lock: true);
            Parents::requireWritable($parent);
            $when = WorkMutation::now();
            $comment = new Comment($actor, $parent, $input->body, $when);
            $this->contributions->add($actor, $comment, $when);

            $task = $parent instanceof Task ? $parent : null;
            $order = $task?->workOrder ?? $parent;
            $assignees = $task !== null ? [$task->assignee] : array_map(
                static fn (Task $item) => $item->assignee, $this->work->unfinishedTasks($order),
            );
            $this->notifications->commentAdded($actor, $when, $comment, $order, $task, $assignees);

            return Contributions::representation($comment);
        });

        return new JsonResponse($body, 201, ['Location' => "/organisations/{$organisationId}/comments/{$body['id']}"]);
    }

    #[Route('/{commentId}', name: 'updateComment', methods: ['PATCH'])]
    public function update(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $commentId,
        #[MapRequestPayload(acceptFormat: 'json')] CommentPatch $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        $body = $this->context->write($organisationId, $user->id,
            function (Membership $actor) use ($commentId, $input): array {
                $comment = $this->contributions->target($actor, $commentId, Comment::class, forWrite: true);
                if ($comment->author->id !== $actor->id) {
                    throw new Problem('forbidden');
                }
                $this->permissions->require($actor, PermissionName::Contribute);

                WorkMutation::version($comment, $input->version);
                Parents::requireWritable($comment->parent());
                $this->contributions->edit($actor, $comment, $input->body, WorkMutation::now());

                return Contributions::representation($comment);
            });

        return new JsonResponse($body);
    }

    #[Route('/{commentId}', name: 'deleteComment', methods: ['DELETE'])]
    public function delete(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $commentId,
        #[MapQueryString(validationFailedStatusCode: 400)] VersionQuery $input,
        #[CurrentUser] User $user,
    ): Response
    {
        $this->context->write($organisationId, $user->id,
            function (Membership $actor) use ($commentId, $input): void {
                $comment = $this->contributions->target($actor, $commentId, Comment::class, forWrite: true);
                $this->contributions->requireDelete($actor, $comment->author);
                WorkMutation::version($comment, (int) $input->version);
                Parents::requireWritable($comment->parent());
                $this->contributions->delete($actor, $comment, WorkMutation::now());
            });

        return new Response(status: 204);
    }
}
