<?php

declare(strict_types=1);

namespace App\Work;

use App\Directory\DirectoryRepository;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Payload\TaskInput;
use App\Http\Payload\TaskPatch;
use App\Http\Payload\TaskTransition;
use App\Http\Payload\VersionQuery;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\RequestMapping;
use App\Notification\NotifyWork;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\LockMode;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;

final readonly class TaskCommands
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private WorkMutation $mutation,
        private TaskChildren $children,
        private DirectoryRepository $directory,
        private EntityManagerInterface $entities,
        private Connection $database,
        private RequestMapping $mapping,
        private NotifyWork $notifications,
    ) {
    }

    public function create(int $organisationId, int $userId, string $orderId, Request $request): array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($orderId, $request): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($orderId, 'workOrderId'), LockMode::PESSIMISTIC_WRITE);
            $this->mutation->requireManage($actor, $order);
            QueryShape::check($request);
            $fields = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] TaskInput $input) => $input)->fields();
            [$assignee, $start, $end] = $this->assignment($actor, $fields);
            self::requireOpenOrder($order);

            $when = WorkMutation::now();
            $task = new Task(
                $actor->organisationId, $order, $fields['title'], $fields['position'],
                $fields['estimatedMinutes'], (int) $fields['hourlyRateMinor'], $when,
            );
            $task->apply($fields, $assignee, $start, $end);
            $this->mutation->lockMemberships($actor, [$assignee]);
            if ($assignee !== null) {
                WorkMutation::eligible($assignee, PermissionName::BeAssignedTasks);
            }
            if ($order->approvedAt !== null) {
                $this->mutation->requireBudget($order->project, $task->estimatedValue());
            }
            $this->checkOverlap($task);
            $this->mutation->create($actor, $task, $when);
            $this->notifications->taskAssignment($actor, $when, $task, null);
            $order->advanceVersion($when);

            return WorkView::task($task);
        });
    }

    public function update(int $organisationId, int $userId, string $id, Request $request): ?array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): ?array {
            $task = $this->work->task($actor, Parameters::pathId($id, 'taskId'), LockMode::PESSIMISTIC_WRITE);
            $order = $task->workOrder;
            $this->mutation->requireManage($actor, $order);
            QueryShape::check($request);
            $fields = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] TaskPatch $input) => $input)->fields();
            [$assignee, $start, $end] = $this->assignment($actor, $fields, $task);
            WorkMutation::version($task, $fields['version']);
            self::requireOpenOrder($order);
            if ($task->state !== 'to_do' && (!in_array($task->state, ['in_progress', 'blocked'], true)
                || $assignee === null || array_diff(array_keys($fields), Task::ASSIGNMENT_FIELDS, ['version']) !== [])) {
                throw new Problem('lifecycle_conflict');
            }

            $before = $task->values();
            $oldAssignee = $task->assignee;
            $scheduleChanges = [];
            if ($task->scheduledStart != $start) {
                $scheduleChanges[] = 'scheduledStart';
            }
            if ($task->scheduledEnd != $end) {
                $scheduleChanges[] = 'scheduledEnd';
            }
            $oldValue = $task->estimatedValue();
            $task->apply($fields, $assignee, $start, $end);
            $reassigned = $oldAssignee?->id !== $assignee?->id;
            if ($reassigned || $scheduleChanges !== []) {
                $this->mutation->lockMemberships($actor, [$oldAssignee, $assignee]);
                if ($reassigned && $assignee !== null) {
                    WorkMutation::eligible($assignee, PermissionName::BeAssignedTasks);
                }
            }
            if ($order->approvedAt !== null
                && ($before['estimatedMinutes'] !== $task->estimatedMinutes || $before['hourlyRateMinor'] !== (string) $task->hourlyRateMinor)) {
                $this->mutation->requireBudget($order->project, $task->estimatedValue() - $oldValue);
            }
            if ($reassigned || $scheduleChanges !== []) {
                $this->checkOverlap($task);
            }

            $when = WorkMutation::now();
            if ($this->mutation->change($actor, $task, 'updated', $when, $before, $scheduleChanges)) {
                $order->advanceVersion($when);
                if ($reassigned) {
                    $this->entities->flush(); // Visibility reflects the post-command assignment.
                    $this->notifications->taskAssignment($actor, $when, $task, $oldAssignee);
                }
            }

            return $this->work->canSeeOrder($actor, $order) ? WorkView::task($task) : null;
        });
    }

    public function transition(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $task = $this->work->task($actor, Parameters::pathId($id, 'taskId'), LockMode::PESSIMISTIC_WRITE);
            $order = $task->workOrder;
            $authorise = function (string $action) use ($actor, $task, $order): void {
                if (in_array($action, Task::ACTIONS, true) && !$this->mutation->canManage($actor, $order)
                    && ($action === 'cancel' || $task->assignee?->id !== $actor->id)) {
                    throw new Problem('forbidden');
                }
            };
            QueryShape::check($request);
            $input = $this->mapping->map(
                $request,
                static fn (#[MapRequestPayload(acceptFormat: 'json')] TaskTransition $input) => $input,
                authoriseAction: $authorise,
            )->fields();
            $authorise($input['action']);
            WorkMutation::version($task, $input['version']);
            self::requireOpenOrder($order);
            [$allowed, $next, $action] = match ($input['action']) {
                'start' => [$task->state === 'to_do' && $task->assignee !== null, 'in_progress', 'started'],
                'block' => [$task->state === 'in_progress', 'blocked', 'blocked'],
                'unblock' => [$task->state === 'blocked', 'in_progress', 'unblocked'],
                'finish' => [$task->state === 'in_progress', 'done', 'finished'],
                'cancel' => [in_array($task->state, Task::UNFINISHED, true), 'cancelled', 'cancelled'],
            };
            if (!$allowed || ($order->state === 'draft' && !($action === 'cancelled' && $task->state === 'to_do'))) {
                throw new Problem('lifecycle_conflict');
            }

            $this->mutation->lockMemberships($actor, [$task->assignee]);
            $when = WorkMutation::now();
            $before = $task->values();
            $task->transition($next, $input['reason'] ?? null, $input['actualMinutes'] ?? null);
            $this->mutation->change($actor, $task, $action, $when, $before);
            if ($action === 'blocked') {
                $this->notifications->taskBlocked($actor, $when, $task);
            }
            if ($action === 'started' && $order->state === 'approved') {
                $before = $order->values();
                $order->transition('in_progress', $when);
                $this->mutation->change($actor, $order, 'started', $when, $before);
            } else {
                $order->advanceVersion($when);
            }

            return WorkView::task($task);
        });
    }

    public function delete(int $organisationId, int $userId, string $id, Request $request): void
    {
        $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): void {
            $task = $this->work->task($actor, Parameters::pathId($id, 'taskId'), LockMode::PESSIMISTIC_WRITE);
            $order = $task->workOrder;
            $this->mutation->requireManage($actor, $order);
            $params = $this->mapping->map($request, static fn (#[MapQueryString(validationFailedStatusCode: 400)] VersionQuery $input) => $input);
            WorkMutation::version($task, (int) $params->version);
            WorkMutation::requireActiveProject($order->project);
            if ($order->state !== 'draft' || $task->state !== 'to_do') {
                throw new Problem('lifecycle_conflict');
            }

            $this->mutation->lockMemberships($actor, [$task->assignee]);
            $when = WorkMutation::now();
            $this->children->delete($actor, $task, $when);
            $this->mutation->deleteTask($actor, $task, $when);
            $order->advanceVersion($when);
        });
    }

    private static function requireOpenOrder(WorkOrder $order): void
    {
        WorkMutation::requireActiveProject($order->project);
        if (!$order->open()) {
            throw new Problem('lifecycle_conflict');
        }
    }

    /** @return array{?Membership, ?DateTimeImmutable, ?DateTimeImmutable} */
    private function assignment(Membership $actor, array $fields, ?Task $task = null): array
    {
        $startSent = array_key_exists('scheduledStart', $fields);
        $endSent = array_key_exists('scheduledEnd', $fields);
        $assigneeSent = array_key_exists('assigneeId', $fields);
        $id = $assigneeSent ? $fields['assigneeId'] : $task?->assignee?->id;
        $start = $startSent ? self::instant($fields['scheduledStart']) : $task?->scheduledStart;
        $end = $endSent ? self::instant($fields['scheduledEnd']) : $task?->scheduledEnd;
        if ($startSent !== $endSent || ($start === null) !== ($end === null)
            || ($start !== null && ($id === null || $start >= $end))) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }
        $assignee = $id === null ? null : $this->directory->membership($actor->organisationId, (int) $id);

        return [$assignee, $start, $end];
    }

    private static function instant(?string $value): ?DateTimeImmutable
    {
        return $value === null ? null : (new DateTimeImmutable($value))->setTimezone(new DateTimeZone('UTC'));
    }

    private function checkOverlap(Task $task): void
    {
        if ($task->scheduledStart === null) {
            return;
        }
        if ($this->database->fetchOne(
            <<<'SQL'
                SELECT 1 FROM tasks
                WHERE organisation_id = :organisation AND assignee_membership_id = :assignee
                    AND state IN ('to_do', 'in_progress', 'blocked')
                    AND scheduled_start < :end AND scheduled_end > :start
                    AND id IS DISTINCT FROM :task
                LIMIT 1
                SQL,
            [
                'organisation' => $task->organisationId, 'assignee' => $task->assignee->id,
                'start' => $task->scheduledStart, 'end' => $task->scheduledEnd, 'task' => $task->id,
            ],
            ['start' => 'precise_timestamp', 'end' => 'precise_timestamp'],
        ) !== false) {
            throw new Problem('schedule_overlap');
        }
    }
}
