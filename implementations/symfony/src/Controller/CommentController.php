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
use App\Http\Parameters;
use App\Http\Payload\CommentInput;
use App\Http\Payload\CommentPatch;
use App\Http\Payload\VersionQuery;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\RequestMapping;
use App\Notification\NotifyWork;
use App\Security\OrganisationPermissions;
use App\Work\WorkContext;
use App\Work\WorkMutation;
use App\Work\WorkRepository;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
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
        private RequestMapping $mapping,
        private WorkRepository $work,
        private NotifyWork $notifications,
    ) {
    }

    #[Route('', name: 'listComments', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse($this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            fn (Membership $actor) => $this->contributions->page($actor, $request, Comment::class)));
    }

    #[Route('', name: 'createComment', methods: ['POST'])]
    public function create(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        $body = $this->context->write($id, $user->id, function (Membership $actor) use ($request): array {
            $this->permissions->require($actor, PermissionName::Contribute);
            QueryShape::check($request);
            $input = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] CommentInput $input) => $input);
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

        return new JsonResponse($body, 201, ['Location' => "/organisations/{$id}/comments/{$body['id']}"]);
    }

    #[Route('/{commentId}', name: 'updateComment', methods: ['PATCH'])]
    public function update(string $organisationId, string $commentId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $body = $this->context->write(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($commentId, $request): array {
                $comment = $this->contributions->target($actor, $commentId, Comment::class, forWrite: true);
                if ($comment->author->id !== $actor->id) {
                    throw new Problem('forbidden');
                }
                $this->permissions->require($actor, PermissionName::Contribute);
                QueryShape::check($request);
                $input = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] CommentPatch $input) => $input);
                WorkMutation::version($comment, $input->version);
                Parents::requireWritable($comment->parent());
                $this->contributions->edit($actor, $comment, $input->body, WorkMutation::now());

                return Contributions::representation($comment);
            });

        return new JsonResponse($body);
    }

    #[Route('/{commentId}', name: 'deleteComment', methods: ['DELETE'])]
    public function delete(string $organisationId, string $commentId, Request $request, #[CurrentUser] User $user): Response
    {
        $this->context->write(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($commentId, $request): void {
                $comment = $this->contributions->target($actor, $commentId, Comment::class, forWrite: true);
                $this->contributions->requireDelete($actor, $comment->author);
                $parameters = $this->mapping->map($request, static fn (#[MapQueryString(validationFailedStatusCode: 400)] VersionQuery $input) => $input);
                WorkMutation::version($comment, (int) $parameters->version);
                Parents::requireWritable($comment->parent());
                $this->contributions->delete($actor, $comment, WorkMutation::now());
            });

        return new Response(status: 204);
    }
}
