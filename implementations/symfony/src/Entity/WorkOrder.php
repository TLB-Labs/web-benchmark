<?php

declare(strict_types=1);

namespace App\Entity;

use App\Http\Representation;
use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'work_orders')]
final class WorkOrder
{
    use VersionedRecord;

    public const STATES = ['draft', 'approved', 'in_progress', 'completed', 'closed', 'cancelled'];
    public const OPEN_STATES = ['draft', 'approved', 'in_progress'];
    public const PRIORITIES = ['low', 'normal', 'high', 'urgent'];
    public const ACTIONS = ['approve', 'complete', 'sign_off', 'refuse_sign_off', 'cancel'];

    #[ORM\Column(type: 'text')]
    public private(set) string $state = 'draft';

    #[ORM\Column(type: 'text')]
    public private(set) string $priority = 'normal';

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $description = null;

    #[ORM\Column(type: 'date_immutable', nullable: true)]
    public private(set) ?DateTimeImmutable $dueDate = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $lastReason = null;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public private(set) ?DateTimeImmutable $approvedAt = null;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public private(set) ?DateTimeImmutable $closedAt = null;

    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public readonly int $organisationId,
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public readonly Project $project,
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'owner_membership_id', nullable: false)]
        public private(set) Membership $owner,
        #[ORM\Column(type: 'bigint')]
        public readonly int $number,
        #[ORM\Column(type: 'text')]
        public private(set) string $title,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function apply(array $changes, Membership $owner): void
    {
        $this->title = $changes['title'] ?? $this->title;
        $this->priority = $changes['priority'] ?? $this->priority;
        $this->owner = $owner;
        if (array_key_exists('description', $changes)) {
            $this->description = $changes['description'];
        }
        if (array_key_exists('dueDate', $changes) && $changes['dueDate'] !== $this->dueDate?->format('Y-m-d')) {
            $this->dueDate = $changes['dueDate'] === null ? null : new DateTimeImmutable($changes['dueDate'].'T00:00:00Z');
        }
    }

    public function transition(string $state, DateTimeImmutable $when, ?string $reason = null): void
    {
        $this->state = $state;
        $this->lastReason = $reason ?? $this->lastReason;
        if ($state === 'approved') {
            $this->approvedAt ??= $when;
        }
        if ($state === 'closed') {
            $this->closedAt = $when;
        }
    }

    public function open(): bool
    {
        return in_array($this->state, self::OPEN_STATES, true);
    }

    public function overdue(string $today): bool
    {
        return $this->open() && $this->dueDate !== null && $this->dueDate->format('Y-m-d') < $today;
    }

    public function values(): array
    {
        return [
            'projectId' => (string) $this->project->id,
            'ownerId' => (string) $this->owner->id,
            'number' => $this->number,
            'title' => $this->title,
            'state' => $this->state,
            'description' => $this->description,
            'priority' => $this->priority,
            'dueDate' => $this->dueDate?->format('Y-m-d'),
            'lastReason' => $this->lastReason,
            'closedAt' => $this->closedAt === null ? null : Representation::instant($this->closedAt),
        ];
    }
}
