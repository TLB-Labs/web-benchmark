<?php

declare(strict_types=1);

namespace App\Work;

use App\Directory\Activity;
use App\Directory\DirectoryLocks;
use App\Entity\Customer;
use App\Entity\Comment;
use App\Entity\Membership;
use App\Entity\MembershipState;
use App\Entity\PermissionName;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Problem;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\DBAL\LockMode;
use Doctrine\ORM\EntityManagerInterface;

final readonly class WorkMutation
{
    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryLocks $locks,
        private OrganisationPermissions $access,
        private WorkRepository $work,
        private Activity $activity,
    ) {
    }

    public static function now(): DateTimeImmutable
    {
        return new DateTimeImmutable('now', new DateTimeZone('UTC'));
    }

    public static function version(Comment|Customer|Project|WorkOrder|Task $record, int $version): void
    {
        if ($record->version !== $version) {
            throw new Problem('stale_version');
        }
    }

    public function canManage(Membership $actor, WorkOrder $order): bool
    {
        return $actor->id === $order->owner->id || $this->access->allows($actor, PermissionName::ManageWorkOrders);
    }

    public function requireManage(Membership $actor, WorkOrder $order): void
    {
        if (!$this->canManage($actor, $order)) {
            throw new Problem('forbidden');
        }
    }

    public function lockProject(Project $project, bool $requireActive = true): void
    {
        $this->entities->lock($project, LockMode::PESSIMISTIC_WRITE);
        if ($requireActive && !$project->active()) {
            throw new Problem('lifecycle_conflict');
        }
    }

    /** @param list<Membership|null> $memberships */
    public function lockMemberships(Membership $actor, array $memberships): void
    {
        $ids = [];
        foreach ($memberships as $membership) {
            if ($membership !== null) {
                $ids[$membership->id] = $membership->id;
            }
        }
        $this->locks->memberships($actor->organisationId, array_values($ids));
    }

    public static function eligible(Membership $member, PermissionName $permission): void
    {
        if ($member->state !== MembershipState::Active || !in_array($permission->value, $member->role->permissions(), true)) {
            throw new Problem('assignment_ineligible');
        }
    }

    public function requireBudget(Project $project, int $increase): void
    {
        if ($this->work->committed($project) + $increase > $project->budgetMinor) {
            throw new Problem('budget_exceeded');
        }
    }

    public function create(Membership $actor, Customer|Project|WorkOrder|Task $record, DateTimeImmutable $when): void
    {
        $this->entities->persist($record);
        $this->entities->flush(); // Activity records use the generated record ID.
        $this->record($actor, $record, 'created', $when, null, $record->values());
    }

    public function change(
        Membership $actor,
        Customer|Project|WorkOrder|Task $record,
        string $action,
        DateTimeImmutable $when,
        array $before,
        array $scheduleChanges = [],
    ): bool {
        $after = $record->values();
        if ($before === $after && $scheduleChanges === []) {
            return false;
        }
        $record->advanceVersion($when);
        $this->record($actor, $record, $action, $when, $before, $after, $scheduleChanges);

        return true;
    }

    public function deleteTask(Membership $actor, Task $task, DateTimeImmutable $when): void
    {
        $this->record($actor, $task, 'deleted', $when, $task->values(), null);
        $this->entities->remove($task);
    }

    private function record(
        Membership $actor,
        Customer|Project|WorkOrder|Task $record,
        string $action,
        DateTimeImmutable $when,
        ?array $before,
        ?array $after,
        array $scheduleChanges = [],
    ): void {
        [$type, $parentType, $parentId, $workOrderId] = match (true) {
            $record instanceof Customer => ['customer', null, null, null],
            $record instanceof Project => ['project', null, null, null],
            $record instanceof WorkOrder => ['work_order', 'project', $record->project->id, $record->id],
            $record instanceof Task => ['task', 'work_order', $record->workOrder->id, $record->workOrder->id],
        };
        $this->activity->record(
            $actor, $action, $type, $record->id, $when, $before, $after, $parentType, $parentId, $workOrderId, $scheduleChanges,
        );
    }
}
