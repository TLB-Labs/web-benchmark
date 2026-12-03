<?php

declare(strict_types=1);

namespace App\Identity;

use App\Directory\DirectoryRepository;
use App\Entity\Token;
use App\Entity\User;
use App\Http\Payload\Credentials;
use App\Http\Problem;
use App\Http\Representation;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\PasswordHasher\Hasher\PasswordHasherFactoryInterface;

final readonly class Sessions
{
    private const UNKNOWN_EMAIL_HASH = '$2y$12$OT2jdX2pkb66/qmgnu592.uZYjPe/MRdVjyu4mHjaKv48A2ZYbHJ.';

    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private PasswordHasherFactoryInterface $hashers,
    ) {
    }

    public function create(Credentials $credentials): array
    {
        $user = $this->directory->userByEmail($credentials->email);
        $valid = $this->hashers->getPasswordHasher(User::class)
            ->verify($user?->getPassword() ?? self::UNKNOWN_EMAIL_HASH, $credentials->password);
        if ($user === null || !$valid) {
            throw new Problem('invalid_credentials');
        }

        $accessToken = rtrim(strtr(base64_encode(random_bytes(32)), '+/', '-_'), '=');
        $token = new Token($user, hash('sha256', $accessToken), new DateTimeImmutable('now', new DateTimeZone('UTC')));
        $this->entities->persist($token);
        $this->entities->flush();

        return ['accessToken' => $accessToken, 'tokenType' => 'Bearer', 'expiresAt' => Representation::instant($token->expiresAt)];
    }

    public function revoke(User $user, #[\SensitiveParameter] string $accessToken): void
    {
        $this->entities->getConnection()->delete('tokens', [
            'digest' => hash('sha256', $accessToken), 'user_id' => $user->id,
        ]);
    }
}
