<?php

declare(strict_types=1);

namespace App\Work;

use App\Entity\Customer;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Problem;
use App\Security\OrganisationPermissions;
use Doctrine\DBAL\LockMode;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\Query;
use Doctrine\ORM\QueryBuilder;

final readonly class WorkRepository
{
    public function __construct(
        private EntityManagerInterface $entities,
        private OrganisationPermissions $access,
    ) {
    }

    public function customer(Membership $actor, int $id, LockMode $lock = LockMode::NONE): Customer
    {
        $query = $this->customers($actor)->andWhere('customer.id = :id')->setParameter('id', $id);
        if ($lock !== LockMode::NONE) {
            $this->lockTarget($query, $actor, $lock, ['customers' => 'customer.id']);
        }

        return $query->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    public function project(Membership $actor, int $id, LockMode $lock = LockMode::NONE): Project
    {
        $query = $this->projects($actor)->andWhere('project.id = :id')->setParameter('id', $id);
        if ($lock === LockMode::PESSIMISTIC_WRITE) {
            $this->lockTarget($query, $actor, LockMode::PESSIMISTIC_READ, ['customers' => 'customer.id']);
        }
        if ($lock !== LockMode::NONE) {
            $this->lockTarget($query, $actor, $lock, ['projects' => 'project.id']);
        }

        return $query->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    public function workOrder(Membership $actor, int $id, LockMode $lock = LockMode::NONE): WorkOrder
    {
        $query = $this->orders($actor)->andWhere('work.id = :id')->setParameter('id', $id);
        if ($lock !== LockMode::NONE) {
            $this->lockTarget($query, $actor, $lock, ['projects' => 'project.id', 'work_orders' => 'work.id']);
        }

        return $query->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    public function task(Membership $actor, int $id, LockMode $lock = LockMode::NONE): Task
    {
        $query = $this->visibleTasks($actor)->andWhere('task.id = :id')->setParameter('id', $id);
        if ($lock !== LockMode::NONE) {
            $this->lockTarget($query, $actor, $lock, [
                'projects' => 'IDENTITY(work.project)', 'work_orders' => 'work.id', 'tasks' => 'task.id',
            ]);
        }

        return $query->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
    }

    /** @param array<string, string> $targets Table name to DQL ID expression, ancestors first. */
    private function lockTarget(QueryBuilder $query, Membership $actor, LockMode $lock, array $targets): void
    {
        // Read only IDs until the locks are held. Doctrine otherwise retains pre-lock entity state.
        $ids = clone $query;
        $ids->select(...array_map(
            static fn (string $table, string $expression) => $expression.' AS '.$table,
            array_keys($targets), array_values($targets),
        ));
        $rows = $ids->getQuery()->getOneOrNullResult(Query::HYDRATE_SCALAR) ?? throw new Problem('not_found');
        $mode = $lock === LockMode::PESSIMISTIC_READ ? 'FOR SHARE' : 'FOR NO KEY UPDATE';
        $database = $this->entities->getConnection();
        foreach ($rows as $table => $id) {
            if ($database->fetchOne("SELECT id FROM $table WHERE organisation_id = ? AND id = ? $mode",
                [$actor->organisationId, $id]) === false) {
                throw new Problem('not_found');
            }
        }
    }

    /** @return list<Task> */
    public function selectedTasks(Membership $actor, array $ids): array
    {
        $tasks = $this->visibleTasks($actor)->andWhere('task.id IN (:ids)')->setParameter('ids', $ids)
            ->getQuery()->getResult();
        if (count($tasks) !== count($ids)) {
            throw new Problem('not_found');
        }

        return $tasks;
    }

    public function customers(Membership $actor): QueryBuilder
    {
        $query = $this->inOrganisation(Customer::class, 'customer', $actor->organisationId);
        if (!$this->seeAll($actor)) {
            $query->andWhere('EXISTS (
                SELECT visible.id FROM '.WorkOrder::class.' visible
                JOIN visible.project ancestor
                WHERE visible.organisationId = :organisation AND ancestor.organisationId = :organisation
                AND ancestor.customer = customer.id AND '.self::orderVisibility('visible').'
            )')->setParameter('actor', $actor->id);
        }

        return $query;
    }

    public function projects(Membership $actor): QueryBuilder
    {
        $query = $this->inOrganisation(Project::class, 'project', $actor->organisationId)
            ->addSelect('customer')->join('project.customer', 'customer');
        if (!$this->seeAll($actor)) {
            $query->andWhere('EXISTS (
                SELECT visible.id FROM '.WorkOrder::class.' visible
                WHERE visible.organisationId = :organisation AND visible.project = project.id
                AND '.self::orderVisibility('visible').'
            )')->setParameter('actor', $actor->id);
        }

        return $query;
    }

    public function orders(Membership $actor): QueryBuilder
    {
        $query = $this->inOrganisation(WorkOrder::class, 'work', $actor->organisationId)
            ->addSelect('project', 'customer', 'owner', 'ownerUser')
            ->join('work.project', 'project')->join('project.customer', 'customer')
            ->join('work.owner', 'owner')->leftJoin('owner.user', 'ownerUser');
        $this->restrictOrders($query, $actor);

        return $query;
    }

    public function dashboardTasks(Membership $actor): QueryBuilder
    {
        return $this->visibleTasks($actor)->join('work.project', 'project')->join('project.customer', 'customer');
    }

    public function reportTasks(Membership $requester): QueryBuilder
    {
        $seeAll = in_array(PermissionName::SeeAllWork->value, $requester->role->permissions(), true);

        return $this->visibleTasks($requester, $seeAll)
            ->join('work.project', 'project')->join('project.customer', 'customer')
            ->andWhere("work.state = 'closed' AND task.state = 'done'");
    }

    public function canSeeOrder(Membership $actor, WorkOrder $order): bool
    {
        if ($order->owner->id === $actor->id || $this->seeAll($actor)) {
            return true;
        }

        return $this->taskRows($order)
            ->andWhere('task.assignee = :actor')->setParameter('actor', $actor->id)
            ->select('task.id')->setMaxResults(1)->getQuery()->getOneOrNullResult() !== null;
    }

    public function tasks(WorkOrder $order): QueryBuilder
    {
        return $this->withAssignee($this->taskRows($order))
            ->addSelect('PUBLIC_ID(task.id) AS HIDDEN publicId')
            ->orderBy('task.position', 'ASC')->addOrderBy('publicId', 'ASC');
    }

    /** @return list<Task> */
    public function unfinishedTasks(WorkOrder $order): array
    {
        return $this->withAssignee($this->taskRows($order))
            ->andWhere('task.state IN (:unfinished)')->setParameter('unfinished', Task::UNFINISHED)
            ->orderBy('task.id', 'ASC')->getQuery()->getResult();
    }

    public function workOrderTotals(WorkOrder $order): array
    {
        return $this->taskRows($order)
            ->select(
                "COALESCE(SUM(CASE WHEN task.state <> 'cancelled' THEN (task.estimatedMinutes * task.hourlyRateMinor + 30) / 60 ELSE 0 END), 0) AS estimated",
                "COALESCE(SUM(CASE WHEN task.state = 'done' THEN (task.actualMinutes * task.hourlyRateMinor + 30) / 60 ELSE 0 END), 0) AS actual",
                "COALESCE(SUM(CASE WHEN task.state <> 'cancelled' THEN 1 ELSE 0 END), 0) AS eligible",
                "COALESCE(SUM(CASE WHEN task.state = 'done' THEN 1 ELSE 0 END), 0) AS done",
                "COALESCE(SUM(CASE WHEN task.state IN ('to_do', 'in_progress', 'blocked') THEN 1 ELSE 0 END), 0) AS unfinished",
            )->getQuery()->getSingleResult();
    }

    public function projectTotals(Project $project, Membership $actor): array
    {
        $orders = $this->projectOrders($project);
        $this->restrictOrders($orders, $actor);
        $counts = $orders->select('work.state', 'COUNT(work.id) AS tally')
            ->groupBy('work.state')->getQuery()->getResult();

        $tasks = $this->projectTasks($project);
        $this->restrictOrders($tasks, $actor);
        $totals = $tasks->select(
            "COALESCE(SUM(CASE WHEN work.approvedAt IS NOT NULL AND task.state <> 'cancelled' THEN (task.estimatedMinutes * task.hourlyRateMinor + 30) / 60 ELSE 0 END), 0) AS committed",
            "COALESCE(SUM(CASE WHEN task.state = 'done' THEN (task.actualMinutes * task.hourlyRateMinor + 30) / 60 ELSE 0 END), 0) AS actual",
            "COALESCE(SUM(CASE WHEN work.approvedAt IS NOT NULL AND task.state <> 'cancelled' THEN 1 ELSE 0 END), 0) AS eligible",
            "COALESCE(SUM(CASE WHEN work.approvedAt IS NOT NULL AND task.state = 'done' THEN 1 ELSE 0 END), 0) AS done",
        )->getQuery()->getSingleResult();

        return $totals + ['counts' => $counts];
    }

    public function committed(Project $project): int
    {
        return (int) $this->projectTasks($project)
            ->select('COALESCE(SUM((task.estimatedMinutes * task.hourlyRateMinor + 30) / 60), 0)')
            ->andWhere("work.approvedAt IS NOT NULL AND task.state <> 'cancelled'")
            ->getQuery()->getSingleScalarResult();
    }

    public function hasOpenOrders(Project $project): bool
    {
        return $this->projectOrders($project)->select('work.id')
            ->andWhere("work.state NOT IN ('closed', 'cancelled')")->setMaxResults(1)
            ->getQuery()->getOneOrNullResult() !== null;
    }

    public function hasActiveProjects(Customer $customer): bool
    {
        return $this->inOrganisation(Project::class, 'project', $customer->organisationId)
            ->select('project.id')->andWhere("project.customer = :customer AND project.state <> 'archived'")
            ->setParameter('customer', $customer->id)->setMaxResults(1)->getQuery()->getOneOrNullResult() !== null;
    }

    public function seeAll(Membership $actor): bool
    {
        return $this->access->allows($actor, PermissionName::SeeAllWork);
    }

    public static function assignedTaskExists(string $orderAlias, string $parameter): string
    {
        $alias = 'assignment'.ucfirst($parameter);

        return 'EXISTS (SELECT '.$alias.'.id FROM '.Task::class.' '.$alias.'
            WHERE '.$alias.'.organisationId = :organisation AND '.$alias.'.workOrder = '.$orderAlias.'.id
            AND '.$alias.'.assignee = :'.$parameter.')';
    }

    private function visibleTasks(Membership $actor, ?bool $seeAll = null): QueryBuilder
    {
        $query = $this->withAssignee($this->inOrganisation(Task::class, 'task', $actor->organisationId))
            ->addSelect('work')->join('task.workOrder', 'work')->andWhere('work.organisationId = :organisation');
        $this->restrictOrders($query, $actor, $seeAll);

        return $query;
    }

    private function withAssignee(QueryBuilder $query): QueryBuilder
    {
        return $query->addSelect('assignee', 'assigneeUser')
            ->leftJoin('task.assignee', 'assignee')->leftJoin('assignee.user', 'assigneeUser');
    }

    private function taskRows(WorkOrder $order): QueryBuilder
    {
        return $this->inOrganisation(Task::class, 'task', $order->organisationId)
            ->andWhere('task.workOrder = :orderId')->setParameter('orderId', $order->id);
    }

    private function projectTasks(Project $project): QueryBuilder
    {
        return $this->inOrganisation(Task::class, 'task', $project->organisationId)
            ->join('task.workOrder', 'work')
            ->andWhere('work.organisationId = :organisation AND work.project = :project')->setParameter('project', $project->id);
    }

    private function projectOrders(Project $project): QueryBuilder
    {
        return $this->inOrganisation(WorkOrder::class, 'work', $project->organisationId)
            ->andWhere('work.project = :project')->setParameter('project', $project->id);
    }

    private function restrictOrders(QueryBuilder $query, Membership $actor, ?bool $seeAll = null): void
    {
        if (!($seeAll ?? $this->seeAll($actor))) {
            $query->andWhere(self::orderVisibility('work'))->setParameter('actor', $actor->id);
        }
    }

    public static function orderVisibility(string $alias): string
    {
        return '('.$alias.'.owner = :actor OR '.$alias.'.id IN (
            SELECT IDENTITY(assigned.workOrder) FROM '.Task::class.' assigned
            WHERE assigned.organisationId = :organisation AND assigned.assignee = :actor
        ))';
    }

    private function inOrganisation(string $entity, string $alias, int $organisationId): QueryBuilder
    {
        return $this->entities->createQueryBuilder()->select($alias)->from($entity, $alias)
            ->where($alias.'.organisationId = :organisation')->setParameter('organisation', $organisationId);
    }
}
