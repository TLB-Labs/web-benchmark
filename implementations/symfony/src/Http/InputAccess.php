<?php

declare(strict_types=1);

namespace App\Http;

use App\Contribution\Contributions;
use App\Contribution\Parents;
use App\Directory\DirectoryRepository;
use App\Doctrine\ReadSnapshot;
use App\Entity\Attachment;
use App\Entity\Comment;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Security\OrganisationPermissions;
use App\Work\TaskCommands;
use App\Work\WorkMutation;
use App\Work\WorkOrderCommands;
use App\Work\WorkRepository;
use Doctrine\DBAL\Connection;
use Symfony\Component\HttpFoundation\Exception\JsonException;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Security\Core\Authentication\Token\Storage\TokenStorageInterface;

final readonly class InputAccess
{
    public function __construct(
        private TokenStorageInterface $tokens,
        private DirectoryRepository $directory,
        private WorkRepository $work,
        private Parents $parents,
        private Contributions $contributions,
        private OrganisationPermissions $permissions,
        private WorkMutation $mutation,
        private TaskCommands $tasks,
        private WorkOrderCommands $orders,
        private ReadSnapshot $snapshot,
        private Connection $database,
    ) {
    }

    public function requireVisible(Request $request, bool $unsupportedMedia): void
    {
        if (!$request->attributes->has('organisationId')) {
            return;
        }
        $organisation = Parameters::pathId($request->attributes->getString('organisationId'), 'organisationId');
        $route = $request->attributes->getString('_route');
        $parentList = in_array($route, ['listComments', 'listAttachments'], true);
        $user = $this->tokens->getToken()->getUser();
        $target = $this->addressedTarget($request);
        if (!$unsupportedMedia && !$parentList && $target === null) {
            $this->directory->requireActiveMembership($organisation, $user->id);

            return;
        }

        $this->snapshot->read(function () use ($request, $organisation, $user, $unsupportedMedia, $parentList, $target, $route): void {
            $actor = $this->directory->activeMembership($organisation, $user->id);
            if ($parentList) {
                $this->requireParent($request, $actor, $route === 'listComments' ? Parents::COMMENTS : Parents::ATTACHMENTS);
            }
            $record = $target === null ? null : $this->visibleTarget($actor, $target, $request);
            if ($unsupportedMedia) {
                $this->requirePermission($request, $route, $actor, $record);
            }
        });
    }

    private function addressedTarget(Request $request): ?string
    {
        foreach (['customerId', 'projectId', 'workOrderId', 'taskId', 'roleId', 'membershipId',
            'commentId', 'attachmentId', 'notificationId', 'reportId'] as $parameter) {
            if ($request->attributes->has($parameter)) {
                return $parameter;
            }
        }

        return null;
    }

    private function requireParent(Request $request, Membership $actor, array $types): void
    {
        QueryShape::check($request->server->getString('QUERY_STRING'), ['parentType' => true, 'parentId' => true], only: true);
        $query = $request->query->all();
        $type = $query['parentType'] ?? null;
        $id = $query['parentId'] ?? null;
        $errors = [];
        if (!in_array($type, $types, true)) {
            $errors[] = Problem::field('query', 'parentType', $type === null ? 'required' : 'invalid_value');
        }
        if (!is_string($id) || Parameters::idError($id) !== null) {
            $errors[] = Problem::field('query', 'parentId', $id === null ? 'required' : 'invalid_format');
        }
        if ($errors !== []) {
            throw new Problem('invalid_parameters', $errors);
        }
        $this->parents->resolve($actor, $type, (int) $id);
    }

    private function visibleTarget(Membership $actor, string $target, Request $request): ?object
    {
        $value = $request->attributes->getString($target);
        $id = Parameters::pathId($value, $target);

        return match ($target) {
            'customerId' => $this->work->customer($actor, $id),
            'projectId' => $this->work->project($actor, $id),
            'workOrderId' => $this->work->workOrder($actor, $id),
            'taskId' => $this->work->task($actor, $id),
            'roleId' => $this->directory->role($actor->organisationId, $id),
            'membershipId' => $this->directory->membership($actor->organisationId, $id),
            'commentId' => $this->contributions->target($actor, $value, Comment::class),
            'attachmentId' => $this->contributions->target($actor, $value, Attachment::class),
            'notificationId' => $this->requireOwnedRecord('notifications', 'recipient_membership_id', $actor, $id),
            'reportId' => $this->permissions->allows($actor, PermissionName::SeeReports)
                ? $this->requireOwnedRecord('reports', 'requester_membership_id', $actor, $id)
                : throw new Problem('not_found'),
        };
    }

    private function requireOwnedRecord(string $table, string $owner, Membership $actor, int $id): ?object
    {
        if ($this->database->fetchOne(
            "SELECT id FROM $table WHERE organisation_id = ? AND $owner = ? AND id = ?",
            [$actor->organisationId, $actor->id, $id],
        ) === false) {
            throw new Problem('not_found');
        }

        return null;
    }

    private function requirePermission(Request $request, string $route, Membership $actor, ?object $target): void
    {
        $grant = match ($route) {
            'updateOrganisation' => PermissionName::UpdateOrganisation,
            'createMembership', 'updateMembership' => PermissionName::ManageMemberships,
            'createRole', 'updateRole' => PermissionName::ManageRoles,
            'createCustomer', 'updateCustomer' => PermissionName::ManageCustomers,
            'createProject', 'updateProject' => PermissionName::ManageProjects,
            'createWorkOrder' => PermissionName::ManageWorkOrders,
            'createComment', 'updateComment' => PermissionName::Contribute,
            'createReport' => PermissionName::SeeReports,
            default => null,
        };
        if ($grant !== null) {
            $this->permissions->require($actor, $grant);
        }
        $action = in_array($route, ['transitionTask', 'transitionWorkOrder'], true) ? self::action($request) : null;
        match ($route) {
            'updateMembership' => $this->permissions->delegate($actor, $target->role->permissions()),
            'updateRole' => $this->permissions->delegate($actor, $target->permissions()),
            'createTask', 'updateWorkOrder' => $this->mutation->requireManage($actor, $target),
            'updateTask' => $this->mutation->requireManage($actor, $target->workOrder),
            'updateComment' => $target->author->id === $actor->id ?: throw new Problem('forbidden'),
            'transitionTask' => $action === null ? null : $this->tasks->authoriseTransition($actor, $target, $action),
            'transitionWorkOrder' => $action === null ? null : $this->orders->authoriseTransition($actor, $target, $action),
            default => null,
        };
    }

    private static function action(Request $request): ?string
    {
        try {
            $action = $request->toArray()['action'] ?? null;

            return is_string($action) ? $action : null;
        } catch (JsonException) {
            return null;
        }
    }
}
