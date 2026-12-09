<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\Membership;
use App\Entity\Organisation;
use App\Entity\Task;
use App\Entity\User;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\QueryShape;
use App\Http\Representation;
use App\Platform\BusinessClock;
use App\Work\WorkContext;
use App\Work\WorkRepository;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

final readonly class DashboardController
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private EntityManagerInterface $entities,
        private BusinessClock $clock,
    ) {
    }

    #[Route('/organisations/{organisationId}/dashboard', name: 'getDashboard', methods: ['GET'])]
    public function __invoke(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse($this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            fn (Membership $actor) => $this->counts($actor, $request, $this->clock->now())));
    }

    private function counts(Membership $actor, Request $request, DateTimeImmutable $asOf): array
    {
        QueryShape::check($request);
        $organisation = $this->entities->find(Organisation::class, $actor->organisationId);
        $today = $asOf->setTimezone(new DateTimeZone($organisation->timeZone))->format('Y-m-d');

        $customers = $this->work->customers($actor)->select('COUNT(customer.id)')->andWhere("customer.state = 'active'");
        $projects = $this->work->projects($actor)->select('COUNT(project.id)')
            ->andWhere("project.state = 'active' AND customer.state = 'active'");
        $orders = $this->work->orders($actor)->andWhere("project.state = 'active' AND customer.state = 'active'");
        $tasks = $this->work->dashboardTasks($actor)->andWhere("project.state = 'active' AND customer.state = 'active'");
        $orderCounts = array_fill_keys(WorkOrder::STATES, 0);
        $taskCounts = array_fill_keys([...Task::UNFINISHED, 'done', 'cancelled'], 0);
        $overdue = 0;
        $statistics = $orders->select('work.state', 'COUNT(work.id) AS tally',
            'SUM(CASE WHEN work.dueDate < :today THEN 1 ELSE 0 END) AS overdue')
            ->setParameter('today', $today)->groupBy('work.state')->getQuery()->getArrayResult();
        foreach ($statistics as $row) {
            $orderCounts[$row['state']] = (int) $row['tally'];
            if (in_array($row['state'], WorkOrder::OPEN_STATES, true)) {
                $overdue += (int) $row['overdue'];
            }
        }
        foreach ($tasks->select('task.state', 'COUNT(task.id) AS tally')->groupBy('task.state')->getQuery()->getArrayResult() as $row) {
            $taskCounts[$row['state']] = (int) $row['tally'];
        }

        return [
            'asOf' => Representation::instant($asOf),
            'activeCustomerCount' => (int) $customers->getQuery()->getSingleScalarResult(),
            'activeProjectCount' => (int) $projects->getQuery()->getSingleScalarResult(),
            'workOrderCountsByState' => $orderCounts,
            'taskCountsByState' => $taskCounts,
            'overdueWorkOrderCount' => $overdue,
        ];
    }
}
