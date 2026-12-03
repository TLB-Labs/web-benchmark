<?php

declare(strict_types=1);

namespace App\Entity;

use DateInterval;
use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'tokens')]
final class Token
{
    use Record;

    #[ORM\Column(type: 'precise_timestamp')]
    public private(set) DateTimeImmutable $expiresAt;

    public function __construct(
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public private(set) User $user,
        #[ORM\Column(type: 'text')]
        private string $digest,
        #[ORM\Column(type: 'precise_timestamp')]
        private DateTimeImmutable $issuedAt,
    ) {
        $this->expiresAt = $issuedAt->add(new DateInterval('PT24H'));
        $this->stamp($issuedAt);
    }
}
