<?php

declare(strict_types=1);

namespace App\Work;

use App\Entity\Customer;
use App\Entity\Membership;
use App\Entity\PermissionName;
use App\Entity\Project;
use App\Http\Input;
use App\Http\Parameters;
use App\Http\Payload\CustomerInput;
use App\Http\Payload\ProjectInput;
use App\Http\Problem;
use App\Security\OrganisationPermissions;
use Doctrine\DBAL\LockMode;
use Symfony\Component\HttpFoundation\Request;

final readonly class HierarchyCommands
{
    public function __construct(
        private WorkContext $context,
        private WorkRepository $work,
        private WorkMutation $mutation,
        private WorkView $view,
        private OrganisationPermissions $access,
        private Input $input,
    ) {
    }

    public function createCustomer(int $organisationId, int $userId, Request $request): ?array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($request): ?array {
            $this->access->require($actor, PermissionName::ManageCustomers);
            Parameters::query($request);
            $fields = $this->input->read($request, CustomerInput::class)->changes;
            $when = WorkMutation::now();

            $customer = new Customer($actor->organisationId, $fields['name'], $when);
            $customer->apply($fields);
            $this->mutation->create($actor, $customer, $when);

            return $this->work->seeAll($actor) ? WorkView::customer($customer) : null;
        });
    }

    public function updateCustomer(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $customer = $this->work->customer($actor, Parameters::pathId($id, 'customerId'), LockMode::PESSIMISTIC_WRITE);
            $this->access->require($actor, PermissionName::ManageCustomers);
            Parameters::query($request);
            $fields = $this->input->read($request, CustomerInput::class, CustomerInput::patchFields(...))->changes;
            $state = self::archiveState($fields);
            WorkMutation::version($customer, $fields['version']);
            if ($state === $customer->state) {
                return WorkView::customer($customer);
            }
            if (($customer->state === 'archived' && $state !== 'active')
                || ($state === 'archived' && $this->work->hasActiveProjects($customer))) {
                throw new Problem('lifecycle_conflict');
            }

            $before = $customer->values();
            $customer->apply($fields);
            $this->mutation->change($actor, $customer, self::action($state), WorkMutation::now(), $before);

            return WorkView::customer($customer);
        });
    }

    public function createProject(int $organisationId, int $userId, Request $request): ?array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($request): ?array {
            $this->access->require($actor, PermissionName::ManageProjects);
            Parameters::query($request);
            $fields = $this->input->read($request, ProjectInput::class)->changes;
            $customer = $this->work->customer($actor, (int) $fields['customerId'], LockMode::PESSIMISTIC_READ);
            if ($customer->state !== 'active') {
                throw new Problem('lifecycle_conflict');
            }

            $when = WorkMutation::now();
            $project = new Project($actor->organisationId, $customer, $fields['name'], (int) $fields['budgetMinor'], $when);
            $project->apply($fields);
            $this->mutation->create($actor, $project, $when);

            return $this->work->seeAll($actor) ? $this->view->project($project, $actor) : null;
        });
    }

    public function updateProject(int $organisationId, int $userId, string $id, Request $request): array
    {
        return $this->context->write($organisationId, $userId, function (Membership $actor) use ($id, $request): array {
            $project = $this->work->project($actor, Parameters::pathId($id, 'projectId'), LockMode::PESSIMISTIC_WRITE);
            $this->access->require($actor, PermissionName::ManageProjects);
            Parameters::query($request);
            $fields = $this->input->read($request, ProjectInput::class, ProjectInput::patchFields(...))->changes;
            $state = self::archiveState($fields);
            WorkMutation::version($project, $fields['version']);
            if ($state === $project->state) {
                return $this->view->project($project, $actor);
            }
            if ($state !== 'active') {
                WorkMutation::requireActiveProject($project);
            }
            if ($project->customer->state !== 'active' || ($state === 'archived' && $this->work->hasOpenOrders($project))) {
                throw new Problem('lifecycle_conflict');
            }
            $budget = isset($fields['budgetMinor']) ? (int) $fields['budgetMinor'] : $project->budgetMinor;
            if ($budget < $project->budgetMinor && $budget < $this->work->committed($project)) {
                throw new Problem('budget_exceeded');
            }

            $before = $project->values();
            $project->apply($fields);
            $this->mutation->change($actor, $project, self::action($state), WorkMutation::now(), $before);

            return $this->view->project($project, $actor);
        });
    }

    private static function archiveState(array $fields): ?string
    {
        if (isset($fields['state']) && count($fields) !== 2) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }

        return $fields['state'] ?? null;
    }

    private static function action(?string $state): string
    {
        return match ($state) {
            'active' => 'restored',
            'archived' => 'archived',
            default => 'updated',
        };
    }
}
