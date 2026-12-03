<?php

declare(strict_types=1);

namespace App\Entity;

use App\Http\Representation;
use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'tasks')]
final class Task
{
    use VersionedRecord;

    public const UNFINISHED = ['to_do', 'in_progress', 'blocked'];
    public const ACTIONS = ['start', 'block', 'unblock', 'finish', 'cancel'];
    public const ASSIGNMENT_FIELDS = ['assigneeId', 'scheduledStart', 'scheduledEnd'];

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'assignee_membership_id')]
    public private(set) ?Membership $assignee = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $description = null;

    #[ORM\Column(type: 'integer', nullable: true)]
    public private(set) ?int $actualMinutes = null;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public private(set) ?DateTimeImmutable $scheduledStart = null;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public private(set) ?DateTimeImmutable $scheduledEnd = null;

    #[ORM\Column(type: 'text')]
    public private(set) string $state = 'to_do';

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $lastReason = null;

    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public readonly int $organisationId,
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public readonly WorkOrder $workOrder,
        #[ORM\Column(type: 'text')]
        public private(set) string $title,
        #[ORM\Column]
        public private(set) int $position,
        #[ORM\Column]
        public private(set) int $estimatedMinutes,
        #[ORM\Column(type: 'bigint')]
        public private(set) int $hourlyRateMinor,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function apply(
        array $changes,
        ?Membership $assignee,
        ?DateTimeImmutable $start,
        ?DateTimeImmutable $end,
    ): void {
        $this->title = $changes['title'] ?? $this->title;
        $this->position = $changes['position'] ?? $this->position;
        $this->estimatedMinutes = $changes['estimatedMinutes'] ?? $this->estimatedMinutes;
        $this->hourlyRateMinor = (int) ($changes['hourlyRateMinor'] ?? $this->hourlyRateMinor);
        if (array_key_exists('description', $changes)) {
            $this->description = $changes['description'];
        }
        $this->assignee = $assignee;
        if ($this->scheduledStart != $start || $this->scheduledEnd != $end) {
            $this->scheduledStart = $start;
            $this->scheduledEnd = $end;
        }
    }

    public function transition(string $state, ?string $reason = null, ?int $minutes = null): void
    {
        $this->state = $state;
        $this->lastReason = $reason ?? $this->lastReason;
        $this->actualMinutes = $minutes;
    }

    public function reopen(string $reason): void
    {
        $this->transition('in_progress', $reason);
        $this->scheduledStart = $this->scheduledEnd = null;
    }

    public function estimatedValue(): int
    {
        return intdiv($this->estimatedMinutes * $this->hourlyRateMinor + 30, 60);
    }

    public function actualValue(): ?int
    {
        return $this->actualMinutes === null ? null : intdiv($this->actualMinutes * $this->hourlyRateMinor + 30, 60);
    }

    public function values(): array
    {
        return [
            'workOrderId' => (string) $this->workOrder->id,
            'assigneeId' => $this->assignee === null ? null : (string) $this->assignee->id,
            'title' => $this->title,
            'description' => $this->description,
            'position' => $this->position,
            'estimatedMinutes' => $this->estimatedMinutes,
            'actualMinutes' => $this->actualMinutes,
            'hourlyRateMinor' => (string) $this->hourlyRateMinor,
            'scheduledStart' => $this->scheduledStart === null ? null : Representation::instant($this->scheduledStart),
            'scheduledEnd' => $this->scheduledEnd === null ? null : Representation::instant($this->scheduledEnd),
            'state' => $this->state,
            'lastReason' => $this->lastReason,
        ];
    }
}
