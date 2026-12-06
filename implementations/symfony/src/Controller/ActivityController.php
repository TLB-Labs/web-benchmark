<?php

declare(strict_types=1);

namespace App\Controller;

use App\Doctrine\Page;
use App\Entity\ActivityRecord;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Report;
use App\Entity\User;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Problem;
use App\Http\Representation;
use App\Security\OrganisationPermissions;
use App\Work\WorkContext;
use App\Work\WorkRepository;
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

        $query = $this->entities->createQueryBuilder()->select('activity')
            ->from(ActivityRecord::class, 'activity')
            ->where('activity.organisationId = :organisation')->setParameter('organisation', $actor->organisationId);
        if (isset($parameters['recordType'])) {
            $query->andWhere('activity.recordType = :recordType')->setParameter('recordType', $parameters['recordType']);
        }
        if (isset($parameters['recordId'])) {
            $query->andWhere('activity.recordId = :recordId')->setParameter('recordId', (int) $parameters['recordId']);
        }

        $visible = $query->expr()->orX("activity.recordType IN ('organisation', 'membership', 'role')");
        if ($this->permissions->allows($actor, PermissionName::SeeReports)) {
            $visible->add("(activity.recordType = 'report' AND activity.recordId IN (
                SELECT report.id FROM ".Report::class." report WHERE report.organisationId = :organisation
                AND report.requester = :actor
            ))");
            $query->setParameter('actor', $actor->id);
        }
        if ($this->permissions->allows($actor, PermissionName::SeeAllWork)) {
            $visible->add("activity.recordType IN ('customer', 'project', 'work_order', 'task', 'comment', 'attachment')");
        } else {
            $workVisibility = WorkRepository::orderVisibility('work');
            $visible->add("EXISTS (
                SELECT work.id FROM ".WorkOrder::class." work JOIN work.project project
                WHERE work.organisationId = :organisation AND {$workVisibility}
                AND (
                    (activity.recordType = 'customer' AND project.customer = activity.recordId)
                    OR (activity.recordType = 'project' AND project.id = activity.recordId)
                    OR (activity.recordType = 'attachment' AND activity.parentType = 'project' AND project.id = activity.parentId)
                    OR (activity.recordType = 'work_order' AND work.id = activity.recordId)
                    OR (activity.recordType IN ('task', 'comment', 'attachment') AND work.id = activity.workOrderId)
                )
            )");
            $query->setParameter('actor', $actor->id);
        }

        $query->andWhere($visible);
        $countQuery = clone $query;
        $query->addSelect('actorMember', 'person', 'PUBLIC_ID(activity.id) AS HIDDEN publicId')
            ->join('activity.actor', 'actorMember')->join('actorMember.user', 'person')
            ->orderBy('activity.occurredAt', SortDirection::Descending)->addOrderBy('publicId', SortDirection::Ascending);
        $page = Page::read($query, 'activity', $parameters, $countQuery);
        $showEmail = $this->permissions->allows($actor, PermissionName::ManageMemberships);
        $page['items'] = array_map(static fn (ActivityRecord $item) => Representation::record($item) + [
            'actor' => Representation::memberReference($item->actor),
            'record' => ['type' => $item->recordType, 'id' => (string) $item->recordId],
            'action' => $item->action,
            'occurredAt' => Representation::instant($item->occurredAt),
        ] + $item->values($showEmail), $page['items']);

        return $page;
    }
}
