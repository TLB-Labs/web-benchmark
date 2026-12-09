<?php

declare(strict_types=1);

namespace App\Work;

use App\Directory\DirectoryRepository;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Payload\WorkOrderInput;
use App\Http\Payload\WorkOrderPatch;
use App\Http\Payload\WorkOrderTransition;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\RequestMapping;
use App\Notification\NotifyWork;
use App\Security\OrganisationPermissions;
use DateTimeImmutable;
use Doctrine\DBAL\LockMode;
use Doctrine\ORM\EntityManagerInterface;
use LogicException;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;

final readonly class WorkOrderCommands
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private WorkMutation $mutation,
        private WorkView $view,
        private DirectoryRepository $directory,
        private OrganisationPermissions $access,
        private EntityManagerInterface $entities,
        private RequestMapping $mapping,
        private NotifyWork $notifications,
    ) {
    }

    public function create(int $organisationId, int $userId, Request $request): ?array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($request): ?array {
            $this->access->require($actor, PermissionName::ManageWorkOrders);
            QueryShape::check($request);
            $fields = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] WorkOrderInput $input) => $input)->fields();
            $project = $this->work->project($actor, (int) $fields['projectId'], LockMode::PESSIMISTIC_READ);
            $owner = $this->directory->membership($actor->organisationId, (int) $fields['ownerId']);
            WorkMutation::requireActiveProject($project);
            $this->mutation->lockMemberships($actor, [$owner]);
            WorkMutation::eligible($owner, PermissionName::OwnWorkOrders);

            $when = WorkMutation::now();
            $number = $this->entities->getConnection()->fetchOne(
                'UPDATE work_order_counters SET last_number = last_number + 1, updated_at = ?
                 WHERE organisation_id = ? RETURNING last_number',
                [$when, $actor->organisationId],
                ['precise_timestamp'],
            );
            if ($number === false) {
                throw new LogicException('Organisation is missing its work order counter.');
            }
            $order = new WorkOrder($actor->organisationId, $project, $owner, (int) $number, $fields['title'], $when);
            $order->apply($fields, $owner);
            $this->mutation->create($actor, $order, $when);

            return $this->work->canSeeOrder($actor, $order) ? $this->view->order($order, $actor) : null;
        });
    }

    public function update(int $organisationId, int $userId, string $id, Request $request): ?array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): ?array {
            $order = $this->work->workOrder($actor, Parameters::pathId($id, 'workOrderId'), LockMode::PESSIMISTIC_WRITE);
            $this->mutation->requireManage($actor, $order);
            QueryShape::check($request);
            $fields = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] WorkOrderPatch $input) => $input)->fields();
            $owner = isset($fields['ownerId'])
                ? $this->directory->membership($actor->organisationId, (int) $fields['ownerId'])
                : $order->owner;
            WorkMutation::version($order, $fields['version']);
            WorkMutation::requireActiveProject($order->project);
            if (!$order->open()) {
                throw new Problem('lifecycle_conflict');
            }
            if ($order->owner->id !== $owner->id) {
                $this->mutation->lockMemberships($actor, [$order->owner, $owner]);
                WorkMutation::eligible($owner, PermissionName::OwnWorkOrders);
            }

            $before = $order->values();
            $order->apply($fields, $owner);
            $when = WorkMutation::now();
            $this->mutation->change($actor, $order, 'updated', $when, $before);
            if ($before['ownerId'] !== (string) $owner->id) {
                $this->notifications->orderEvent($actor, $when, $order, 'work_order_owner_changed', [$owner]);
            }

            return $this->work->canSeeOrder($actor, $order) ? $this->view->order($order, $actor) : null;
        });
    }

    public function transition(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($id, 'workOrderId'), LockMode::PESSIMISTIC_WRITE);
            $authorise = function (string $action) use ($actor, $order): void {
                match ($action) {
                    'approve' => $this->access->require($actor, PermissionName::ApproveWorkOrders),
                    'sign_off', 'refuse_sign_off' => $this->access->require($actor, PermissionName::SignOffWorkOrders),
                    'cancel' => $this->access->require($actor, PermissionName::ManageWorkOrders),
                    'complete' => $this->mutation->requireManage($actor, $order),
                    default => null,
                };
            };
            QueryShape::check($request);
            $input = $this->mapping->map(
                $request,
                static fn (#[MapRequestPayload(acceptFormat: 'json')] WorkOrderTransition $input) => $input,
                authoriseAction: $authorise,
            )->fields();
            $authorise($input['action']);
            $selected = isset($input['taskIds']) ? $this->work->selectedTasks($actor, $input['taskIds']) : [];
            WorkMutation::version($order, $input['version']);
            WorkMutation::requireActiveProject($order->project);

            $when = WorkMutation::now();
            $before = $order->values();
            $action = match ($input['action']) {
                'approve' => $this->approve($actor, $order, $when),
                'complete' => $this->complete($actor, $order, $when),
                'sign_off' => $this->signOff($actor, $order, $when),
                'refuse_sign_off' => $this->refuse($actor, $order, $selected, $input['reason'], $when),
                'cancel' => $this->cancel($actor, $order, $input['reason'], $when),
            };
            $this->mutation->change($actor, $order, $action, $when, $before);
            $this->entities->flush(); // The detail roll-ups and preview include the cascade.

            return $this->view->order($order, $actor);
        });
    }

    private function approve(Membership $actor, WorkOrder $order, DateTimeImmutable $when): string
    {
        if ($order->state !== 'draft') {
            throw new Problem('lifecycle_conflict');
        }
        $estimated = (int) $this->work->workOrderTotals($order)['estimated'];
        if ($estimated <= 0) {
            throw new Problem('lifecycle_conflict');
        }
        $this->mutation->requireBudget($order->project, $estimated);
        $order->transition('approved', $when);

        $this->notifications->orderEvent($actor, $when, $order, 'work_order_approved', [$order->owner]);

        return 'approved';
    }

    private function complete(Membership $actor, WorkOrder $order, DateTimeImmutable $when): string
    {
        if ($order->state !== 'in_progress') {
            throw new Problem('lifecycle_conflict');
        }
        $totals = $this->work->workOrderTotals($order);
        if ((int) $totals['unfinished'] !== 0 || (int) $totals['done'] === 0) {
            throw new Problem('lifecycle_conflict');
        }
        $order->transition('completed', $when);

        $this->notifications->orderEvent($actor, $when, $order, 'work_order_completed',
            $this->directory->signOffRecipients($actor->organisationId));

        return 'completed';
    }

    private function signOff(Membership $actor, WorkOrder $order, DateTimeImmutable $when): string
    {
        if ($order->state !== 'completed') {
            throw new Problem('lifecycle_conflict');
        }
        $order->transition('closed', $when);

        $this->notifications->orderEvent($actor, $when, $order, 'work_order_signed_off', [$order->owner]);

        return 'signed_off';
    }

    /** @param list<Task> $tasks */
    private function refuse(Membership $actor, WorkOrder $order, array $tasks, string $reason, DateTimeImmutable $when): string
    {
        if ($order->state !== 'completed') {
            throw new Problem('lifecycle_conflict');
        }
        foreach ($tasks as $task) {
            if ($task->workOrder->id !== $order->id || $task->state !== 'done') {
                throw new Problem('lifecycle_conflict');
            }
        }

        $this->mutation->lockMemberships($actor, array_map(static fn (Task $task) => $task->assignee, $tasks));
        foreach ($tasks as $task) {
            $before = $task->values();
            $task->reopen($reason);
            $this->mutation->change($actor, $task, 'reopened', $when, $before);
        }
        $order->transition('in_progress', $when, $reason);

        $this->notifications->signOffRefused($actor, $when, $order, $tasks);

        return 'refused_sign_off';
    }

    private function cancel(Membership $actor, WorkOrder $order, string $reason, DateTimeImmutable $when): string
    {
        if (!$order->open()) {
            throw new Problem('lifecycle_conflict');
        }
        $tasks = $this->work->unfinishedTasks($order);
        $this->mutation->lockMemberships($actor, array_map(static fn (Task $task) => $task->assignee, $tasks));
        foreach ($tasks as $task) {
            $before = $task->values();
            $task->transition('cancelled', $reason);
            $this->mutation->change($actor, $task, 'cancelled', $when, $before);
        }
        $order->transition('cancelled', $when, $reason);

        $this->notifications->orderEvent($actor, $when, $order, 'work_order_cancelled', [
            $order->owner, ...array_map(static fn (Task $task) => $task->assignee, $tasks),
        ]);

        return 'cancelled';
    }
}
