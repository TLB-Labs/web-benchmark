<?php

declare(strict_types=1);

namespace App\Security;

use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\PermissionName;
use App\Entity\User;
use Symfony\Component\Security\Core\Authentication\Token\TokenInterface;
use Symfony\Component\Security\Core\Authorization\Voter\Vote;
use Symfony\Component\Security\Core\Authorization\Voter\Voter;

final class PermissionVoter extends Voter
{
    public const DELEGATE = 'delegate_permissions';

    protected function supports(string $attribute, mixed $subject): bool
    {
        return ($subject instanceof Membership && PermissionName::tryFrom($attribute) !== null)
            || ($subject instanceof Delegation && $attribute === self::DELEGATE);
    }

    protected function voteOnAttribute(string $attribute, mixed $subject, TokenInterface $token, ?Vote $vote = null): bool
    {
        $actor = $subject instanceof Delegation ? $subject->actor : $subject;
        $user = $token->getUser();
        if (!$user instanceof User || $actor->state !== MembershipState::Active || $actor->user?->id !== $user->id) {
            return false;
        }

        $required = $subject instanceof Delegation ? $subject->permissions : [$attribute];

        return array_diff($required, $actor->role->permissions()) === [];
    }
}
