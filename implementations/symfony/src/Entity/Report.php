<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'reports')]
final class Report
{
    use Record;

    public const STATES = ['queued', 'running', 'ready', 'failed'];

    #[ORM\Column(type: 'text')]
    public private(set) string $state = 'queued';

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $objectKey = null;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public private(set) ?DateTimeImmutable $finishedAt = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $failureCode = null;

    #[ORM\Column(type: 'bigint')]
    public readonly int $organisationId;

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'requester_membership_id', nullable: false)]
        public readonly Membership $requester,
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'project_id')]
        public readonly ?Project $project,
        #[ORM\Column(type: 'guid')]
        public readonly string $idempotencyKey,
        #[ORM\Column(type: 'date_immutable')]
        public readonly DateTimeImmutable $fromDate,
        #[ORM\Column(type: 'date_immutable')]
        public readonly DateTimeImmutable $toDate,
        #[ORM\Column(type: 'text')]
        public readonly string $timeZone,
        DateTimeImmutable $when,
    ) {
        $this->organisationId = $requester->organisationId;
        $this->stamp($when);
    }

    public function values(): array
    {
        return [
            'requesterId' => (string) $this->requester->id,
            'projectId' => $this->project === null ? null : (string) $this->project->id,
            'fromDate' => $this->fromDate->format('Y-m-d'), 'toDate' => $this->toDate->format('Y-m-d'),
            'timeZone' => $this->timeZone, 'state' => $this->state,
        ];
    }
}
