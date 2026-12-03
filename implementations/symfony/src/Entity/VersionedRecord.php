<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

trait VersionedRecord
{
    use Record;

    #[ORM\Column]
    public private(set) int $version = 1;

    public function advanceVersion(DateTimeImmutable $when): void
    {
        ++$this->version;
        $this->updatedAt = $when;
    }
}
