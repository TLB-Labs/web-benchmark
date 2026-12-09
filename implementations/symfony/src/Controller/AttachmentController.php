<?php

declare(strict_types=1);

namespace App\Controller;

use App\Contribution\AttachmentUpload;
use App\Contribution\Contributions;
use App\Contribution\Parents;
use App\Entity\Attachment;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\User;
use App\Http\ObjectDownload;
use App\Http\OrganisationTargetResolver;
use App\Http\Payload\AttachmentQuery;
use App\Http\Problem;
use App\Http\WorkResponses;
use App\Queue\DeleteObject;
use App\Queue\JobId;
use App\Security\OrganisationPermissions;
use App\Storage\Objects;
use App\Work\WorkContext;
use App\Work\WorkMutation;
use Doctrine\ORM\EntityManagerInterface;
use League\Flysystem\FilesystemException;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\ValueResolver;
use Symfony\Component\Messenger\MessageBusInterface;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/attachments')]
final readonly class AttachmentController
{
    public function __construct(
        private WorkContext $context,
        private Contributions $contributions,
        private Parents $parents,
        private OrganisationPermissions $permissions,
        private EntityManagerInterface $entities,
        private Objects $objects,
        private MessageBusInterface $jobs,
        private WorkResponses $responses,
    ) {
    }

    #[Route('', name: 'listAttachments', methods: ['GET'])]
    public function list(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        #[MapQueryString(validationFailedStatusCode: 400)] AttachmentQuery $input,
        #[CurrentUser] User $user,
    ): JsonResponse
    {
        return new JsonResponse($this->context->read($organisationId, $user->id,
            fn (Membership $actor) => $this->contributions->page($actor, $input, Attachment::class)));
    }

    #[Route('', name: 'createAttachment', methods: ['POST'])]
    public function create(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        Request $request,
        #[CurrentUser] User $user,
    ): Response
    {
        [$type, $parentId, $file, $mediaType] = $this->context->read($organisationId, $user->id,
            function (Membership $actor) use ($request): array {
                $this->permissions->require($actor, PermissionName::Contribute);

                $input = AttachmentUpload::read($request);
                Parents::requireWritable($this->parents->resolve($actor, $input[0], $input[1]));

                return $input;
            });
        // The write transaction must reload membership, permissions and ancestry after the upload.
        $this->entities->clear();
        $key = "attachments/{$organisationId}/".JobId::generate();
        try {
            $this->objects->upload($key, $file, $mediaType);
        } catch (FilesystemException) {
            throw new Problem('service_unavailable');
        }

        $body = $this->context->write($organisationId, $user->id, function (Membership $actor) use ($type, $parentId, $file, $mediaType, $key): array {
            $this->permissions->require($actor, PermissionName::Contribute);
            $parent = $this->parents->resolve($actor, $type, $parentId, lock: true);
            Parents::requireWritable($parent);
            $when = WorkMutation::now();
            $item = new Attachment($actor, $parent, $key, $file->getClientOriginalName(), $mediaType, $file->getSize(), $when);
            $this->contributions->add($actor, $item, $when);

            return Contributions::representation($item);
        });

        return $this->responses->created($body, 'downloadAttachment', 'attachmentId', $organisationId);
    }

    #[Route('/{attachmentId}', name: 'downloadAttachment', methods: ['GET'])]
    public function download(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $attachmentId,
        #[CurrentUser] User $user,
    ): Response
    {
        $item = $this->context->read($organisationId, $user->id,
            fn (Membership $actor) => $this->contributions->target($actor, $attachmentId, Attachment::class));
        try {
            $stream = $this->objects->read($item->objectKey);
        } catch (FilesystemException) {
            throw new Problem('service_unavailable');
        }

        return new ObjectDownload($stream, $item->mediaType, ObjectDownload::attachmentDisposition($item->fileName), $item->sizeBytes);
    }

    #[Route('/{attachmentId}', name: 'deleteAttachment', methods: ['DELETE'])]
    public function delete(
        #[ValueResolver(OrganisationTargetResolver::class)] int $organisationId,
        string $attachmentId,
        #[CurrentUser] User $user,
    ): Response
    {
        $this->context->write($organisationId, $user->id,
            function (Membership $actor) use ($attachmentId): void {
                $item = $this->contributions->target($actor, $attachmentId, Attachment::class, forWrite: true);
                $this->contributions->requireDelete($actor, $item->uploader);

                Parents::requireWritable($item->parent());
                $this->contributions->delete($actor, $item, WorkMutation::now());
                $this->jobs->dispatch(new DeleteObject(JobId::generate(), $item->objectKey));
            });

        return new Response(status: 204);
    }
}
