<?php

declare(strict_types=1);

namespace App\Directory;

use App\Entity\ActivityRecord;
use App\Entity\Membership;
use DateTimeImmutable;
use Doctrine\ORM\EntityManagerInterface;

final readonly class Activity
{
    public function __construct(private EntityManagerInterface $entities)
    {
    }

    public function record(
        Membership $actor,
        string $action,
        string $recordType,
        int $recordId,
        DateTimeImmutable $when,
        ?array $before,
        ?array $after,
        ?string $parentType = null,
        ?int $parentId = null,
        ?int $workOrderId = null,
        array $changedFields = [],
    ): void {
        if ($before !== null && $after !== null && !($recordType === 'comment' && $action === 'updated')) {
            $changed = array_filter(
                $after,
                static fn (string $key): bool => $before[$key] !== $after[$key] || in_array($key, $changedFields, true),
                ARRAY_FILTER_USE_KEY,
            );
            if ($changed === []) {
                return;
            }
            $before = array_intersect_key($before, $changed);
            $after = $changed;
        }

        $this->entities->persist(new ActivityRecord(
            $actor, $action, $recordType, $recordId, $when, $before, $after, $parentType, $parentId, $workOrderId,
        ));
    }
}
