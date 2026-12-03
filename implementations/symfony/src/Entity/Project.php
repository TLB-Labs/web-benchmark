<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'projects')]
final class Project
{
    use VersionedRecord;

    #[ORM\Column(type: 'text')]
    public private(set) string $state = 'active';

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $description = null;

    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public readonly int $organisationId,
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public readonly Customer $customer,
        #[ORM\Column(type: 'text')]
        public private(set) string $name,
        #[ORM\Column(type: 'bigint')]
        public private(set) int $budgetMinor,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function apply(array $changes): void
    {
        $this->name = $changes['name'] ?? $this->name;
        $this->state = $changes['state'] ?? $this->state;
        if (array_key_exists('description', $changes)) {
            $this->description = $changes['description'];
        }
        if (isset($changes['budgetMinor'])) {
            $this->budgetMinor = (int) $changes['budgetMinor'];
        }
    }

    public function active(): bool
    {
        return $this->state === 'active' && $this->customer->state === 'active';
    }

    public function values(): array
    {
        return [
            'customerId' => (string) $this->customer->id,
            'name' => $this->name,
            'state' => $this->state,
            'description' => $this->description,
            'budgetMinor' => (string) $this->budgetMinor,
        ];
    }
}
