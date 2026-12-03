<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'activity_records')]
final class ActivityRecord
{
    use Record;

    #[ORM\Column(type: 'bigint')]
    private int $organisationId;

    #[ORM\Column(type: 'jsonb', nullable: true)]
    private mixed $beforeValues;

    #[ORM\Column(type: 'jsonb', nullable: true)]
    private mixed $afterValues;

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'actor_membership_id', nullable: false)]
        public Membership $actor,
        #[ORM\Column(type: 'text')]
        public string $action,
        #[ORM\Column(type: 'text')]
        public string $recordType,
        #[ORM\Column(type: 'bigint')]
        public int $recordId,
        #[ORM\Column(type: 'precise_timestamp')]
        public DateTimeImmutable $occurredAt,
        ?array $beforeValues,
        ?array $afterValues,
        #[ORM\Column(type: 'text', nullable: true)]
        private ?string $parentType = null,
        #[ORM\Column(type: 'bigint', nullable: true)]
        private ?int $parentId = null,
        #[ORM\Column(type: 'bigint', nullable: true)]
        private ?int $workOrderId = null,
    ) {
        $this->organisationId = $actor->organisationId;
        $this->beforeValues = $beforeValues === null ? null : (object) $beforeValues;
        $this->afterValues = $afterValues === null ? null : (object) $afterValues;
        $this->stamp($occurredAt);
    }

    public function values(bool $showEmail): array
    {
        $before = $this->beforeValues === null ? null : (object) $this->beforeValues;
        $after = $this->afterValues === null ? null : (object) $this->afterValues;
        if ($this->recordType === 'membership' && !$showEmail) {
            if ($before !== null) {
                $before = clone $before;
                unset($before->email);
            }
            if ($after !== null) {
                $after = clone $after;
                unset($after->email);
            }
        }

        return ['before' => $before, 'after' => $after];
    }
}
