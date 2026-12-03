<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'organisations')]
final class Organisation
{
    use VersionedRecord;

    public function __construct(
        #[ORM\Column(type: 'text')]
        public private(set) string $name,
        #[ORM\Column(type: 'text')]
        public private(set) string $currency,
        #[ORM\Column(type: 'text')]
        public private(set) string $timeZone,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function revise(string $name, string $timeZone, DateTimeImmutable $when): void
    {
        if ($this->name !== $name || $this->timeZone !== $timeZone) {
            $this->name = $name;
            $this->timeZone = $timeZone;
            $this->advanceVersion($when);
        }
    }

    public function settings(): array
    {
        return ['name' => $this->name, 'currency' => $this->currency, 'timeZone' => $this->timeZone];
    }
}
