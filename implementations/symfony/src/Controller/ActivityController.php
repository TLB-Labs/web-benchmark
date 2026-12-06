<?php

declare(strict_types=1);

namespace App\Controller;

use App\Entity\ActivityRecord;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\User;
use App\Http\Parameters;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use App\Work\WorkContext;
use Doctrine\ORM\EntityManagerInterface;
use SortDirection;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

final readonly class ActivityController
{
    private const TYPES = ['organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment', 'report'];

    public function __construct(
        private WorkContext $context,
        private OrganisationPermissions $permissions,
        private EntityManagerInterface $entities,
    ) {
    }

    #[Route('/organisations/{organisationId}/activity-log', name: 'listActivityRecords', methods: ['GET'])]
    public function __invoke(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse($this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            fn (Membership $actor) => $this->page($actor, $request)));
    }

    private function page(Membership $actor, Request $request): array
    {
        $this->permissions->require($actor, PermissionName::SeeActivityLog);
        $parameters = Parameters::query($request, Parameters::pagination() + [
            'recordType' => static fn (string $value) => in_array($value, self::TYPES, true) ? null : 'invalid_value',
            'recordId' => Parameters::idError(...),
        ]);
        if (isset($parameters['recordId']) && !isset($parameters['recordType'])) {
            throw new Problem('invalid_parameters', [Problem::field('query', 'recordId', 'invalid_combination')]);
        }

        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        [$total, $ids] = $this->selectPage($actor, $parameters, $offset, $limit);
        $records = $ids === [] ? [] : $this->entities->createQueryBuilder()
            ->select('activity', 'actorMember', 'person', 'PUBLIC_ID(activity.id) AS HIDDEN publicId')
            ->from(ActivityRecord::class, 'activity')
            ->join('activity.actor', 'actorMember')->join('actorMember.user', 'person')
            ->where('activity.organisationId = :organisation AND activity.id IN (:ids)')
            ->setParameter('organisation', $actor->organisationId)->setParameter('ids', $ids)
            ->orderBy('activity.occurredAt', SortDirection::Descending)->addOrderBy('publicId', SortDirection::Ascending)
            ->getQuery()->getResult();

        $showEmail = $this->permissions->allows($actor, PermissionName::ManageMemberships);
        $items = array_map(static fn (ActivityRecord $item) => Representation::record($item) + [
            'actor' => Representation::memberReference($item->actor),
            'record' => ['type' => $item->recordType, 'id' => (string) $item->recordId],
            'action' => $item->action,
            'occurredAt' => Representation::instant($item->occurredAt),
        ] + $item->values($showEmail), $records);

        return compact('items', 'offset', 'limit', 'total');
    }

    private function selectPage(Membership $actor, array $parameters, int $offset, int $limit): array
    {
        $db = $this->entities->getConnection();
        $filters = ['organisation' => $actor->organisationId];
        $base = $db->createQueryBuilder()->from('activity_records', 'a')->where('a.organisation_id = :organisation');
        if (isset($parameters['recordType'])) {
            $base->andWhere('a.record_type = :kind');
            $filters['kind'] = $parameters['recordType'];
        }
        if (isset($parameters['recordId'])) {
            $base->andWhere('a.record_id = :record');
            $filters['record'] = (int) $parameters['recordId'];
        }

        $scope = '';
        if ($this->permissions->allows($actor, PermissionName::SeeAllWork)) {
            $branches = ["a.record_type IN ('organisation', 'membership', 'role', 'customer', 'project', 'work_order', 'task', 'comment', 'attachment')"];
        } else {
            $scope = <<<'SQL'
                WITH order_ids AS (
                    SELECT id FROM work_orders WHERE organisation_id = :organisation AND owner_membership_id = :actor
                    UNION
                    SELECT work_order_id FROM tasks WHERE organisation_id = :organisation AND assignee_membership_id = :actor
                ), project_ids AS (
                    SELECT DISTINCT project_id FROM work_orders
                    WHERE organisation_id = :organisation AND id IN (SELECT id FROM order_ids)
                ), visible_projects AS (
                    SELECT id, customer_id FROM projects
                    WHERE organisation_id = :organisation AND id IN (SELECT project_id FROM project_ids)
                )
                SQL;
            $filters['actor'] = $actor->id;
            $branches = [
                "a.record_type IN ('organisation', 'membership', 'role')",
                "a.record_type = 'customer' AND a.record_id IN (SELECT customer_id FROM visible_projects)",
                "a.record_type = 'project' AND a.record_id IN (SELECT id FROM visible_projects)",
                "a.record_type = 'work_order' AND a.record_id IN (SELECT id FROM order_ids)",
                "a.record_type = 'attachment' AND a.parent_type = 'project' AND a.parent_id IN (SELECT id FROM visible_projects)",
                "a.record_type IN ('task', 'comment', 'attachment') AND a.work_order_id IS NOT NULL
                     AND a.parent_type IS DISTINCT FROM 'project' AND a.work_order_id IN (SELECT id FROM order_ids)",
            ];
        }
        if ($this->permissions->allows($actor, PermissionName::SeeReports)) {
            $filters['actor'] = $actor->id;
            $branches[] = "a.record_type = 'report' AND a.record_id IN (
                SELECT id FROM reports WHERE organisation_id = :organisation AND requester_membership_id = :actor
            )";
        }

        $counts = array_map(
            fn (string $branch) => (clone $base)->select('COUNT(*) AS total')->andWhere($branch)->getSQL(),
            $branches,
        );
        $total = (int) $db->fetchOne("$scope SELECT SUM(total) FROM (".implode(' UNION ALL ', $counts).') counts', $filters);
        if ($offset >= $total) {
            return [$total, []];
        }
        $page = $base->select('a.id')->andWhere($base->expr()->or(...$branches))
            ->orderBy('a.occurred_at', 'DESC')->addOrderBy('a.id::text COLLATE "C"', 'ASC')
            ->setFirstResult($offset)->setMaxResults($limit);
        return [$total, $db->fetchFirstColumn("$scope ".$page->getSQL(), $filters)];
    }
}
