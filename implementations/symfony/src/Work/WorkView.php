<?php

declare(strict_types=1);

namespace App\Work;

use App\Entity\Customer;
use App\Entity\Membership;
use App\Entity\Organisation;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Representation;
use App\Platform\BusinessClock;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;

final readonly class WorkView
{
    public function __construct(
        private WorkRepository $work,
        private EntityManagerInterface $entities,
        private BusinessClock $clock,
    ) {
    }

    public function today(Membership $actor): string
    {
        $organisation = $this->entities->find(Organisation::class, $actor->organisationId);

        return $this->clock->now()->setTimezone(new DateTimeZone($organisation->timeZone))->format('Y-m-d');
    }

    public static function customer(Customer $customer, bool $detail = true): array
    {
        $summary = Representation::record($customer) + ['name' => $customer->name, 'state' => $customer->state];

        return $detail ? $summary + $customer->values() : $summary;
    }

    public static function projectSummary(Project $project): array
    {
        return Representation::record($project) + [
            'name' => $project->name,
            'state' => $project->state,
            'customer' => self::named($project->customer),
            'budgetMinor' => (string) $project->budgetMinor,
        ];
    }

    public function project(Project $project, Membership $actor): array
    {
        $totals = $this->work->projectTotals($project, $actor);
        $counts = array_fill_keys(WorkOrder::STATES, 0);
        foreach ($totals['counts'] as $row) {
            $counts[$row['state']] = (int) $row['tally'];
        }

        return self::projectSummary($project) + [
            'description' => $project->description,
            'committedMinor' => (string) $totals['committed'],
            'actualValueMinor' => (string) $totals['actual'],
            'remainingMinor' => (string) ($project->budgetMinor - (int) $totals['committed']),
            'progressPercent' => self::progress((int) $totals['done'], (int) $totals['eligible']),
            'workOrderCountsByState' => $counts,
            'workScope' => $this->work->seeAll($actor) ? 'all' : 'visible',
        ];
    }

    public static function orderSummary(WorkOrder $order, string $today): array
    {
        return Representation::record($order) + [
            'project' => self::named($order->project),
            'number' => $order->number,
            'title' => $order->title,
            'priority' => $order->priority,
            'state' => $order->state,
            'owner' => self::membership($order->owner),
            'dueDate' => $order->dueDate?->format('Y-m-d'),
            'overdue' => $order->overdue($today),
        ];
    }

    public function order(WorkOrder $order, Membership $actor): array
    {
        $body = self::orderSummary($order, $this->today($actor));
        $body['project']['customer'] = self::named($order->project->customer);
        $totals = $this->work->workOrderTotals($order);
        $tasks = $this->work->tasks($order)->setMaxResults(10)->getQuery()->getResult();

        return $body + [
            'description' => $order->description,
            'lastReason' => $order->lastReason,
            'closedAt' => $order->closedAt === null ? null : Representation::instant($order->closedAt),
            'estimatedValueMinor' => (string) $totals['estimated'],
            'actualValueMinor' => (string) $totals['actual'],
            'progressPercent' => self::progress((int) $totals['done'], (int) $totals['eligible']),
            'taskPreview' => array_map(self::taskPreview(...), $tasks),
        ];
    }

    public static function task(Task $task): array
    {
        $values = $task->values();
        unset($values['assigneeId']);
        $actual = $task->actualValue();

        return self::taskPreview($task) + Representation::record($task) + $values + [
            'estimatedValueMinor' => (string) $task->estimatedValue(),
            'actualValueMinor' => $actual === null ? null : (string) $actual,
        ];
    }

    private static function taskPreview(Task $task): array
    {
        return [
            'id' => (string) $task->id,
            'title' => $task->title,
            'state' => $task->state,
            'position' => $task->position,
            'assignee' => $task->assignee === null ? null : self::membership($task->assignee),
        ];
    }

    private static function named(Customer|Project $record): array
    {
        return ['id' => (string) $record->id, 'name' => $record->name];
    }

    private static function membership(Membership $membership): array
    {
        return ['id' => (string) $membership->id, 'name' => $membership->user->name];
    }

    private static function progress(int $done, int $eligible): int
    {
        return $eligible === 0 ? 0 : intdiv(100 * $done, $eligible);
    }
}
