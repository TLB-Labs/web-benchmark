<?php

declare(strict_types=1);

namespace App\Contribution;

use App\Directory\Activity;
use App\Doctrine\Page;
use App\Entity\Attachment;
use App\Entity\Comment;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Payload\AttachmentQuery;
use App\Http\Payload\CommentQuery;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\Query;
use Doctrine\ORM\QueryBuilder;
use SortDirection;

final readonly class Contributions
{
    public function __construct(
        private EntityManagerInterface $entities,
        private Parents $parents,
        private Activity $activity,
        private OrganisationPermissions $permissions,
    ) {
    }

    public function page(Membership $actor, AttachmentQuery|CommentQuery $input, string $entity): array
    {
        $parent = $this->parents->resolve($actor, $input->parentType, (int) $input->parentId);
        $parameters = get_object_vars($input);
        $relationship = match (Parents::type($parent)) {
            'work_order' => 'workOrder',
            'task' => 'task',
            'project' => 'project',
        };
        $page = Page::read($this->query($actor, $entity)
            ->andWhere('item.'.$relationship.' = :parent')->setParameter('parent', $parent->id)
            ->addSelect('PUBLIC_ID(item.id) AS HIDDEN publicId')
            ->orderBy('item.createdAt', SortDirection::Descending)->addOrderBy('publicId', SortDirection::Ascending), 'item', $parameters);
        $page['items'] = array_map(self::representation(...), $page['items']);

        return $page;
    }

    public function target(Membership $actor, string $id, string $entity, bool $forWrite = false): Comment|Attachment
    {
        $id = Parameters::pathId($id, $entity === Comment::class ? 'commentId' : 'attachmentId');
        $query = $this->query($actor, $entity)->andWhere('item.id = :id')->setParameter('id', $id);
        if ($forWrite) {
            $parentQuery = (clone $query)->select('IDENTITY(item.task) AS task', 'IDENTITY(item.workOrder) AS work_order');
            if ($entity === Attachment::class) {
                $parentQuery->addSelect('IDENTITY(item.project) AS project');
            }
            $parent = $parentQuery->getQuery()->getOneOrNullResult(Query::HYDRATE_SCALAR) ?? throw new Problem('not_found');
            $type = array_key_first(array_filter($parent, static fn ($parentId) => $parentId !== null));
            $this->parents->resolve($actor, $type, (int) $parent[$type], lock: true);

            // Task deletion takes the ancestor locks before deleting contributions.
            $table = $entity === Comment::class ? 'comments' : 'attachments';
            if ($this->entities->getConnection()->fetchOne(
                "SELECT id FROM $table WHERE organisation_id = ? AND id = ? FOR UPDATE", [$actor->organisationId, $id],
            ) === false) {
                throw new Problem('not_found');
            }
        }

        $item = $query->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
        if (!$forWrite) {
            $parent = $item->parent();
            $this->parents->resolve($actor, Parents::type($parent), $parent->id);
        }

        return $item;
    }

    public function requireDelete(Membership $actor, Membership $author): void
    {
        if ($actor->id !== $author->id) {
            $this->permissions->require($actor, PermissionName::ManageWorkOrders);
        }
    }

    public function add(Membership $actor, Comment|Attachment $item, DateTimeImmutable $when): void
    {
        $this->entities->persist($item);
        $this->entities->flush();
        $this->record($actor, $item, 'created', $when, null, self::values($item));
    }

    public function edit(Membership $actor, Comment $comment, string $body, DateTimeImmutable $when): void
    {
        if ($comment->body !== $body) {
            $comment->body = $body;
            $comment->advanceVersion($when);
            $this->record($actor, $comment, 'updated', $when, [], []);
        }
    }

    public function delete(Membership $actor, Comment|Attachment $item, DateTimeImmutable $when): void
    {
        $this->record($actor, $item, 'deleted', $when, self::values($item), null);
        $this->entities->remove($item);
    }

    public static function representation(Comment|Attachment $item): array
    {
        $parent = $item->parent();
        return Representation::record($item) + ['parent' => self::reference($parent)] + match (true) {
            $item instanceof Comment => ['author' => Representation::memberReference($item->author), 'body' => $item->body],
            default => ['uploader' => Representation::memberReference($item->uploader)] + self::fileFields($item),
        };
    }

    private function query(Membership $actor, string $entity): QueryBuilder
    {
        $member = $entity === Comment::class ? 'author' : 'uploader';
        return $this->entities->createQueryBuilder()->select('item', 'contributor', 'person')->from($entity, 'item')
            ->join('item.'.$member, 'contributor')->join('contributor.user', 'person')
            ->where('item.organisationId = :organisation')->setParameter('organisation', $actor->organisationId);
    }

    private function record(Membership $actor, Comment|Attachment $item, string $action, DateTimeImmutable $when, ?array $before, ?array $after): void
    {
        $parent = $item->parent();
        $type = $item instanceof Comment ? 'comment' : 'attachment';
        $this->activity->record($actor, $action, $type, $item->id, $when, $before, $after,
            Parents::type($parent), $parent->id, Parents::order($parent)?->id);
    }

    private static function reference(Project|WorkOrder|Task $parent): array
    {
        return ['type' => Parents::type($parent), 'id' => (string) $parent->id];
    }

    private static function values(Comment|Attachment $item): array
    {
        return ['parent' => self::reference($item->parent())] + ($item instanceof Comment
            ? ['authorId' => (string) $item->author->id]
            : ['uploaderId' => (string) $item->uploader->id] + self::fileFields($item));
    }

    private static function fileFields(Attachment $item): array
    {
        return ['fileName' => $item->fileName, 'mediaType' => $item->mediaType, 'sizeBytes' => $item->sizeBytes];
    }
}
