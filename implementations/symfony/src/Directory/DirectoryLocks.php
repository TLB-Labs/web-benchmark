<?php

declare(strict_types=1);

namespace App\Directory;

use App\Http\Problem;
use Doctrine\DBAL\ArrayParameterType;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\ParameterType;

final readonly class DirectoryLocks
{
    public function __construct(private Connection $database)
    {
    }

    public function email(string $email): void
    {
        $this->database->fetchOne('SELECT pg_advisory_xact_lock(hashtextextended(?, 0))', [$email]);
    }

    public function organisation(int $id): void
    {
        if ($this->database->fetchOne('SELECT id FROM organisations WHERE id = ? FOR UPDATE', [$id]) === false) {
            throw new Problem('not_found');
        }
    }

    public function membership(int $organisationId, int $id): void
    {
        $this->memberships($organisationId, [$id]);
    }

    /** @param list<int> $ids */
    public function memberships(int $organisationId, array $ids): void
    {
        if ($ids === []) {
            return;
        }
        $locked = $this->database->fetchFirstColumn(
            'SELECT id FROM memberships WHERE organisation_id = ? AND id IN (?) ORDER BY id FOR UPDATE',
            [$organisationId, $ids],
            [ParameterType::INTEGER, ArrayParameterType::INTEGER],
        );
        if (count($locked) !== count($ids)) {
            throw new Problem('not_found');
        }
    }
}
