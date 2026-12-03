<?php

declare(strict_types=1);

namespace App\Security;

use App\Entity\Token;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\Security\Core\Exception\BadCredentialsException;
use Symfony\Component\Security\Http\AccessToken\AccessTokenHandlerInterface;
use Symfony\Component\Security\Http\Authenticator\Passport\Badge\UserBadge;

final readonly class DatabaseTokenHandler implements AccessTokenHandlerInterface
{
    public function __construct(private EntityManagerInterface $entities)
    {
    }

    public function getUserBadgeFrom(#[\SensitiveParameter] string $accessToken): UserBadge
    {
        $token = $this->entities->createQueryBuilder()
            ->select('token', 'account')
            ->from(Token::class, 'token')
            ->join('token.user', 'account')
            ->where('token.digest = :digest AND token.expiresAt > :now')
            ->setParameter('digest', hash('sha256', $accessToken))
            ->setParameter('now', new DateTimeImmutable('now', new DateTimeZone('UTC')), 'precise_timestamp')
            ->getQuery()->getOneOrNullResult();

        if ($token === null) {
            throw new BadCredentialsException();
        }

        return new UserBadge($token->user->getUserIdentifier(), static fn () => $token->user);
    }
}
