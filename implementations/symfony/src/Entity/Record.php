<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

trait Record
{
    #[ORM\Id, ORM\Column(type: 'bigint'), ORM\GeneratedValue(strategy: 'IDENTITY')]
    public private(set) ?int $id = null;

    #[ORM\Column(type: 'precise_timestamp')]
    public private(set) DateTimeImmutable $createdAt;

    #[ORM\Column(type: 'precise_timestamp')]
    public private(set) DateTimeImmutable $updatedAt;

    private function stamp(DateTimeImmutable $when): void
    {
        $this->createdAt = $this->updatedAt = $when;
    }
}
