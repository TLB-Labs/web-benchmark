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

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(name: 'actor_membership_id', nullable: false)]
        private Membership $actor,
        #[ORM\Column(type: 'text')]
        private string $action,
        #[ORM\Column(type: 'text')]
        private string $recordType,
        #[ORM\Column(type: 'bigint')]
        private int $recordId,
        #[ORM\Column(type: 'precise_timestamp')]
        private DateTimeImmutable $occurredAt,
        #[ORM\Column(type: 'jsonb', nullable: true)]
        private ?array $beforeValues,
        #[ORM\Column(type: 'jsonb', nullable: true)]
        private ?array $afterValues,
        #[ORM\Column(type: 'text', nullable: true)]
        private ?string $parentType = null,
        #[ORM\Column(type: 'bigint', nullable: true)]
        private ?int $parentId = null,
        #[ORM\Column(type: 'bigint', nullable: true)]
        private ?int $workOrderId = null,
    ) {
        $this->organisationId = $actor->organisationId;
        $this->stamp($occurredAt);
    }
}
