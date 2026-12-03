<?php

declare(strict_types=1);

namespace App\Entity;

use DateTimeImmutable;
use Doctrine\ORM\Mapping as ORM;

#[ORM\Entity, ORM\Table(name: 'memberships')]
final class Membership
{
    use VersionedRecord;

    #[ORM\Column(type: 'text', nullable: true)]
    public private(set) ?string $invitedEmail;

    #[ORM\Column(type: 'text', enumType: MembershipState::class)]
    public private(set) MembershipState $state;

    public function __construct(
        #[ORM\Column(type: 'bigint')]
        public private(set) int $organisationId,
        #[ORM\ManyToOne, ORM\JoinColumn(nullable: false)]
        public private(set) Role $role,
        #[ORM\ManyToOne]
        public private(set) ?User $user,
        string $email,
        DateTimeImmutable $when,
    ) {
        $this->invitedEmail = $user === null ? $email : null;
        $this->state = $user === null ? MembershipState::Invited : MembershipState::Active;
        $role->markHeld();
        $this->stamp($when);
    }

    public function activate(User $user, DateTimeImmutable $when): void
    {
        $this->user = $user;
        $this->invitedEmail = null;
        $this->state = MembershipState::Active;
        $this->advanceVersion($when);
    }

    public function revise(Role $role, MembershipState $state, DateTimeImmutable $when): void
    {
        if ($this->role !== $role || $this->state !== $state) {
            $this->role = $role;
            $this->state = $state;
            $role->markHeld();
            $this->advanceVersion($when);
        }
    }

    public function email(): string
    {
        return $this->user === null ? strtolower($this->invitedEmail) : strtolower($this->user->email);
    }

    public function values(): array
    {
        return [
            'userId' => $this->user === null ? null : (string) $this->user->id,
            'name' => $this->user?->name,
            'email' => $this->email(),
            'roleId' => (string) $this->role->id,
            'state' => $this->state->value,
        ];
    }
}
