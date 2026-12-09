<?php

declare(strict_types=1);

namespace App\Work;

use App\Doctrine\Page;
use App\Entity\Customer;
use App\Entity\Membership;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Payload\CustomerQuery;
use App\Http\Payload\PageQuery;
use App\Http\Payload\ProjectQuery;
use App\Http\Payload\WorkOrderQuery;
use Doctrine\ORM\QueryBuilder;

final readonly class WorkRead
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private WorkView $view,
    ) {
    }

    public function customers(int $organisationId, int $userId, CustomerQuery $input): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($input): array {
            $params = get_object_vars($input);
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

    public function customer(int $organisationId, int $userId, string $id): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id): array {
            $customer = $this->work->customer($actor, Parameters::pathId($id, 'customerId'));

            return WorkView::customer($customer);
        });
    }

    public function projects(int $organisationId, int $userId, ProjectQuery $input): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($input): array {
            $params = get_object_vars($input);
            $query = $this->work->projects($actor);
            if (isset($params['customerId'])) {
                $query->andWhere('project.customer = :filterCustomer')->setParameter('filterCustomer', (int) $params['customerId']);
            }
            $page = $this->archivePage($query, 'project', $params);
            $page['items'] = array_map(WorkView::projectSummary(...), $page['items']);

            return $page;
        });
    }

    public function project(int $organisationId, int $userId, string $id): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id): array {
            $project = $this->work->project($actor, Parameters::pathId($id, 'projectId'));

            return $this->view->project($project, $actor);
        });
    }

    public function orders(int $organisationId, int $userId, WorkOrderQuery $input): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($input): array {
            $params = get_object_vars($input);
            $today = $this->view->today($actor);
            $query = $this->work->orders($actor)->orderBy('work.number', 'DESC');
            $this->filterOrders($query, $params, $today);

            $page = Page::read($query, 'work', $params);
            $page['items'] = array_map(static fn (WorkOrder $order) => WorkView::orderSummary($order, $today), $page['items']);

            return $page;
        });
    }

    public function order(int $organisationId, int $userId, string $id): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($id, 'workOrderId'));

            return $this->view->order($order, $actor);
        });
    }

    public function tasks(int $organisationId, int $userId, string $orderId, PageQuery $input): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($orderId, $input): array {
            $order = $this->work->workOrder($actor, Parameters::pathId($orderId, 'workOrderId'));
            $params = get_object_vars($input);

            $page = Page::read($this->work->tasks($order), 'task', $params);
            $page['items'] = array_map(WorkView::task(...), $page['items']);

            return $page;
        });
    }

    public function task(int $organisationId, int $userId, string $id): array
    {
        return $this->context->read($organisationId, $userId, function (Membership $actor) use ($id): array {
            $task = $this->work->task($actor, Parameters::pathId($id, 'taskId'));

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

    private static function pattern(string $query): string
    {
        return '%'.strtr(strtolower(trim($query, ' ')), ['!' => '!!', '%' => '!%', '_' => '!_']).'%';
    }
}
