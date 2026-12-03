<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;
use Symfony\Component\Security\Core\User\PasswordAuthenticatedUserInterface;
use Symfony\Component\Security\Core\User\UserInterface;

#[ORM\Entity, ORM\Table(name: 'users')]
final class User implements UserInterface, PasswordAuthenticatedUserInterface
{
    use Record;

    public function __construct(
        #[ORM\Column(type: 'text')]
        public private(set) string $name,
        #[ORM\Column(type: 'text')]
        public private(set) string $email,
        #[ORM\Column(type: 'text')]
        private string $passwordHash,
        DateTimeImmutable $when,
    ) {
        $this->stamp($when);
    }

    public function getPassword(): string
    {
        return $this->passwordHash;
    }

    public function getUserIdentifier(): string
    {
        return $this->email;
    }

    public function getRoles(): array
    {
        return [];
    }
}
