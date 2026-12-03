<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'attachments')]
final class Attachment
{
    use Record;

    #[ORM\Column(type: 'bigint')]
    public readonly int $organisationId;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'project_id')]
    public readonly ?Project $project;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'work_order_id')]
    public readonly ?WorkOrder $workOrder;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'task_id')]
    public readonly ?Task $task;

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'uploader_membership_id', nullable: false)]
        public readonly Membership $uploader,
        Project|WorkOrder|Task $parent,
        #[ORM\Column(type: 'text')]
        public readonly string $objectKey,
        #[ORM\Column(type: 'text')]
        public readonly string $fileName,
        #[ORM\Column(type: 'text')]
        public readonly string $mediaType,
        #[ORM\Column]
        public readonly int $sizeBytes,
        DateTimeImmutable $when,
    ) {
        $this->organisationId = $uploader->organisationId;
        $this->project = $parent instanceof Project ? $parent : null;
        $this->workOrder = $parent instanceof WorkOrder ? $parent : null;
        $this->task = $parent instanceof Task ? $parent : null;
        $this->stamp($when);
    }

    public function parent(): Project|WorkOrder|Task
    {
        return $this->task ?? $this->workOrder ?? $this->project;
    }
}
