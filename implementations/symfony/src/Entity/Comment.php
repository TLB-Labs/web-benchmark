<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'comments')]
final class Comment
{
    use VersionedRecord;

    #[ORM\Column(type: 'bigint')]
    public readonly int $organisationId;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'work_order_id')]
    public readonly ?WorkOrder $workOrder;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'task_id')]
    public readonly ?Task $task;

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'author_membership_id', nullable: false)]
        public readonly Membership $author,
        WorkOrder|Task $parent,
        #[ORM\Column(type: 'text')]
        public string $body,
        DateTimeImmutable $when,
    ) {
        $this->organisationId = $author->organisationId;
        $this->workOrder = $parent instanceof WorkOrder ? $parent : null;
        $this->task = $parent instanceof Task ? $parent : null;
        $this->stamp($when);
    }

    public function parent(): WorkOrder|Task
    {
        return $this->task ?? $this->workOrder;
    }
}
