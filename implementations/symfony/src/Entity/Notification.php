<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'notifications')]
final class Notification
{
    use Record;

    #[ORM\Column(type: 'bigint')]
    public readonly int $organisationId;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'recipient_membership_id', nullable: false)]
    public readonly Membership $recipient;

    #[ORM\ManyToOne, ORM\JoinColumn(name: 'actor_membership_id')]
    public readonly ?Membership $actor;

    #[ORM\Column(type: 'precise_timestamp')]
    public readonly DateTimeImmutable $eventAt;

    #[ORM\Column(type: 'precise_timestamp', nullable: true)]
    public ?DateTimeImmutable $readAt;

    public function markRead(DateTimeImmutable $when): void
    {
        if ($this->readAt === null) {
            $this->readAt = $this->updatedAt = $when;
        }
    }
}
