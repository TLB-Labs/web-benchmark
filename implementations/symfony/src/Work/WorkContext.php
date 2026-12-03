<?php

declare(strict_types=1);

namespace App\Work;

use App\Directory\DirectoryLocks;
use App\Directory\DirectoryRepository;
use App\Doctrine\ReadSnapshot;
use Closure;
use Doctrine\ORM\EntityManagerInterface;

final readonly class WorkContext
{
    public function __construct(
        private ReadSnapshot $snapshot,
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private DirectoryLocks $locks,
    ) {
    }

    public function read(int $organisationId, int $userId, Closure $read): mixed
    {
        return $this->snapshot->read(fn () => $read($this->directory->activeMembership($organisationId, $userId)));
    }

    public function write(int $organisationId, int $userId, Closure $command): mixed
    {
        $result = $this->entities->wrapInTransaction(function () use ($organisationId, $userId, $command) {
            $this->locks->organisation($organisationId);

            return $command($this->directory->activeMembership($organisationId, $userId));
        });
        // Future delivery runs here after the business changes and activity records commit.
        return $result;
    }
}
