<?php

declare(strict_types=1);

namespace App\Work;

use App\Doctrine\Page;
use App\Entity\Customer;
use App\Entity\Membership;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Payload\Fields;
use Doctrine\ORM\QueryBuilder;
use Symfony\Component\HttpFoundation\Request;

final readonly class WorkRead
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private WorkView $view,
    ) {
    }

    public function customers(int $organisationId, int $userId, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($request): array {
            $params = Parameters::query($request, Parameters::pagination() + [
                'state' => self::archiveState(...),
                'q' => self::searchError(...),
            ]);
            $query = $this->work->customers($actor);
            if (isset($params['q'])) {
                $query->andWhere("ASCII_FOLD(customer.name) LIKE :search ESCAPE '!'")
                    ->setParameter('search', self::pattern($params['q']));
            }

            $page = $this->archivePage($query, 'customer', $params);
            $page['items'] = array_map(static fn (Customer $record) => WorkView::customer($record, detail: false), $page['items']);

            return $page;
        });
    }

    public function customer(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $customer = $this->work->customer($actor, Parameters::pathId($id, 'customerId'));
            Parameters::query($request);

            return WorkView::customer($customer);
        });
    }

    public function projects(int $organisationId, int $userId, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($request): array {
            $params = Parameters::query($request, Parameters::pagination() + [
                'state' => self::archiveState(...),
                'customerId' => Parameters::idError(...),
            ]);
            $query = $this->work->projects($actor);
            if (isset($params['customerId'])) {
                $query->andWhere('project.customer = :filterCustomer')->setParameter('filterCustomer', (int) $params['customerId']);
            }
            $page = $this->archivePage($query, 'project', $params);
            $page['items'] = array_map(WorkView::projectSummary(...), $page['items']);

            return $page;
        });
    }

    public function project(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $project = $this->work->project($actor, Parameters::pathId($id, 'projectId'));
            Parameters::query($request);

            return $this->view->project($project, $actor);
        });
    }

    public function orders(int $organisationId, int $userId, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($request): array {
            $boolean = static fn (string $value): ?string => in_array($value, ['true', 'false'], true) ? null : 'invalid_value';
            $params = Parameters::query($request, Parameters::pagination() + [
                'q' => self::searchError(...),
                'projectId' => Parameters::idError(...),
                'state' => static fn (string $value) => in_array($value, WorkOrder::STATES, true) ? null : 'invalid_value',
                'priority' => static fn (string $value) => in_array($value, WorkOrder::PRIORITIES, true) ? null : 'invalid_value',
                'ownerId' => Parameters::idError(...),
                'assigneeId' => Parameters::idError(...),
                'overdue' => $boolean,
                'includeArchived' => $boolean,
            ]);
            $today = $this->view->today($actor);
            $query = $this->work->orders($actor)->orderBy('work.number', 'DESC');
            $this->filterOrders($query, $params, $today);

            $page = Page::read($query, 'work', $params);
            $page['items'] = array_map(static fn (WorkOrder $order) => WorkView::orderSummary($order, $today), $page['items']);

            return $page;
        });
    }

    public function order(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($id, 'workOrderId'));
            Parameters::query($request);

            return $this->view->order($order, $actor);
        });
    }

    public function tasks(int $organisationId, int $userId, string $orderId, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($orderId, $request): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($orderId, 'workOrderId'));
            $params = Parameters::query($request, Parameters::pagination());

            $page = Page::read($this->work->tasks($order), 'task', $params);
            $page['items'] = array_map(WorkView::task(...), $page['items']);

            return $page;
        });
    }

    public function task(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $task = $this->work->task($actor, Parameters::pathId($id, 'taskId'));
            Parameters::query($request);

            return WorkView::task($task);
        });
    }

    private function archivePage(QueryBuilder $query, string $alias, array $params): array
    {
        $state = $params['state'] ?? 'active';
        if ($state !== 'all') {
            $query->andWhere($alias.'.state = :state')->setParameter('state', $state);
        }
        $query->addSelect('PUBLIC_ID('.$alias.'.id) AS HIDDEN publicId')
            ->orderBy($alias.'.createdAt', 'DESC')->addOrderBy('publicId', 'ASC');

        return Page::read($query, $alias, $params);
    }

    private function filterOrders(QueryBuilder $query, array $params, string $today): void
    {
        foreach (['projectId' => 'project', 'state' => 'state', 'priority' => 'priority', 'ownerId' => 'owner'] as $filter => $field) {
            if (isset($params[$filter])) {
                $query->andWhere('work.'.$field.' = :'.$filter)->setParameter($filter, $params[$filter]);
            }
        }
        if (isset($params['assigneeId'])) {
            $query->andWhere(WorkRepository::assignedTaskExists('work', 'assigneeFilter'))
                ->setParameter('assigneeFilter', (int) $params['assigneeId']);
        }
        if (($params['includeArchived'] ?? 'false') === 'false') {
            $query->andWhere("project.state = 'active' AND customer.state = 'active'");
        }
        if (isset($params['overdue'])) {
            $overdue = '(work.dueDate IS NOT NULL AND work.dueDate < :today AND work.state IN (:openStates))';
            $query->andWhere($params['overdue'] === 'true' ? $overdue : 'NOT '.$overdue)
                ->setParameter('today', $today)->setParameter('openStates', WorkOrder::OPEN_STATES);
        }
        if (isset($params['q'])) {
            $search = trim($params['q'], ' ');
            $like = "ASCII_FOLD(work.title) LIKE :search ESCAPE '!'";
            if (Parameters::idError($search) === null && $search <= 9007199254740991) {
                $like = '('.$like.' OR work.number = :number)';
                $query->setParameter('number', (int) $search);
            }
            $query->andWhere($like)->setParameter('search', self::pattern($search));
        }
    }

    private static function archiveState(string $value): ?string
    {
        return in_array($value, ['active', 'archived', 'all'], true) ? null : 'invalid_value';
    }

    private static function searchError(string $value): ?string
    {
        return Fields::textError(trim($value, ' '), 100);
    }

    private static function pattern(string $query): string
    {
        return '%'.strtr(strtolower(trim($query, ' ')), ['!' => '!!', '%' => '!%', '_' => '!_']).'%';
    }
}
