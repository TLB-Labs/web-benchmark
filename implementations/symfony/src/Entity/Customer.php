<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'customers')]
final class Customer
{
    use VersionedRecord;

    #[ORM\Column(type: 'text')]
    public private(set) string $state = 'active';

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $contactName = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $email = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $phone = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $postalAddress = null;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $notes = null;

    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public readonly int $organisationId,
        #[ORM\Column(type: 'text')]
        public private(set) string $name,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function apply(array $changes): void
    {
        foreach (array_intersect_key($changes, $this->values()) as $field => $value) {
            $this->$field = $value;
        }
    }

    public function values(): array
    {
        return [
            'name' => $this->name,
            'state' => $this->state,
            'contactName' => $this->contactName,
            'email' => $this->email,
            'phone' => $this->phone,
            'postalAddress' => $this->postalAddress,
            'notes' => $this->notes,
        ];
    }
}
