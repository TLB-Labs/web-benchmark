<?php

namespace Prototype\Entity;

use DateTimeImmutable;
use Doctrine\Common\Collections\ArrayCollection;
use Doctrine\Common\Collections\Collection;
use Doctrine\ORM\Mapping as ORM;

#[ORM\MappedSuperclass]
abstract class Record
{
    #[ORM\Id]
    #[ORM\GeneratedValue(strategy: 'IDENTITY')]
    #[ORM\Column(type: 'bigint')]
    public int $id;

    #[ORM\Column(name: 'created_at', type: 'timestamp6')]
    public DateTimeImmutable $createdAt;

    #[ORM\Column(name: 'updated_at', type: 'timestamp6')]
    public DateTimeImmutable $updatedAt;

    public function __construct()
    {
        $this->createdAt = $this->updatedAt = new DateTimeImmutable();
    }
}

#[ORM\MappedSuperclass]
abstract class Owned extends Record
{
    #[ORM\Column(name: 'organisation_id', type: 'bigint')]
    public int $organisationId;
}

#[ORM\Entity]
#[ORM\Table(name: 'organisations')]
class Organisation extends Record
{
    #[ORM\Column(type: 'text')]
    public string $name;
}

#[ORM\Entity]
#[ORM\Table(name: 'memberships')]
class Membership extends Owned
{
    #[ORM\Column(name: 'invited_email', type: 'text')]
    public string $invitedEmail;
}

#[ORM\Entity]
#[ORM\Table(name: 'projects')]
class Project extends Owned
{
    #[ORM\Column(type: 'text')]
    public string $title;
}

#[ORM\Entity]
#[ORM\Table(name: 'work_order_counters')]
class WorkOrderCounter extends Owned
{
    #[ORM\Column(name: 'last_number', type: 'bigint')]
    public int $lastNumber;
}

#[ORM\Entity]
#[ORM\Table(name: 'work_orders')]
class WorkOrder extends Owned
{
    #[ORM\Column(name: 'project_id', type: 'bigint')]
    public int $projectId;

    #[ORM\Column(name: 'owner_membership_id', type: 'bigint')]
    public int $ownerMembershipId;

    #[ORM\Column(type: 'bigint')]
    public int $number;

    #[ORM\Column(type: 'text')]
    public string $title;

    #[ORM\OneToMany(targetEntity: Task::class, mappedBy: 'workOrder')]
    public Collection $tasks;

    #[ORM\OneToMany(targetEntity: Comment::class, mappedBy: 'workOrder')]
    public Collection $comments;

    public function __construct()
    {
        parent::__construct();
        $this->tasks = new ArrayCollection();
        $this->comments = new ArrayCollection();
    }
}

#[ORM\Entity]
#[ORM\Table(name: 'tasks')]
class Task extends Owned
{
    #[ORM\ManyToOne(inversedBy: 'tasks')]
    #[ORM\JoinColumn(name: 'work_order_id', nullable: false)]
    public WorkOrder $workOrder;

    #[ORM\Column(name: 'assignee_membership_id', type: 'bigint', nullable: true)]
    public ?int $assigneeMembershipId = null;

    #[ORM\Column(type: 'text')]
    public string $title;

    #[ORM\OneToMany(targetEntity: Comment::class, mappedBy: 'task')]
    public Collection $comments;

    public function __construct()
    {
        parent::__construct();
        $this->comments = new ArrayCollection();
    }
}

#[ORM\Entity]
#[ORM\Table(name: 'comments')]
class Comment extends Owned
{
    #[ORM\Column(name: 'author_membership_id', type: 'bigint')]
    public int $authorMembershipId;

    #[ORM\ManyToOne(inversedBy: 'comments')]
    #[ORM\JoinColumn(name: 'work_order_id', nullable: true)]
    public ?WorkOrder $workOrder = null;

    #[ORM\ManyToOne(inversedBy: 'comments')]
    #[ORM\JoinColumn(name: 'task_id', nullable: true)]
    public ?Task $task = null;

    #[ORM\Column(type: 'text')]
    public string $body;
}

#[ORM\Entity]
#[ORM\Table(name: 'attachments')]
class Attachment extends Owned
{
    #[ORM\Column(name: 'uploader_membership_id', type: 'bigint')]
    public int $uploaderMembershipId;

    #[ORM\ManyToOne]
    #[ORM\JoinColumn(name: 'project_id', nullable: true)]
    public ?Project $project = null;

    #[ORM\ManyToOne]
    #[ORM\JoinColumn(name: 'work_order_id', nullable: true)]
    public ?WorkOrder $workOrder = null;

    #[ORM\ManyToOne]
    #[ORM\JoinColumn(name: 'task_id', nullable: true)]
    public ?Task $task = null;

    #[ORM\Column(name: 'object_key', type: 'text', unique: true)]
    public string $objectKey;
}
