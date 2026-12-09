<?php

namespace App\Actions;

use App\Models\ActivityRecord;
use App\Models\CanonicalModel;
use App\Models\Customer;
use App\Models\Membership;
use App\Models\Project;
use App\Models\User;
use App\Support\MembershipWriteLocks;
use App\Support\Problem;
use App\Support\ProjectRollups;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class ManageWorkRecords
{
    public function createCustomer(User $user, Membership $membership, array $input): ?Customer
    {
        return DB::transaction(function () use ($user, $membership, $input): ?Customer {
            $actor = MembershipWriteLocks::workActor($user, $membership);
            Gate::forUser($user)->authorize('manage', [Customer::class, $actor]);

            $customer = new Customer;
            $this->create($actor, $customer, 'customer', Customer::FIELDS, $input);

            return $actor->role->grants('see_all_work') ? $customer : null;
        });
    }

    public function updateCustomer(User $user, Membership $membership, string $id, array $input): Customer
    {
        return DB::transaction(function () use ($user, $membership, $id, $input): Customer {
            $actor = MembershipWriteLocks::workActor($user, $membership);
            $customer = $this->lockCustomer($actor, $id);
            Gate::forUser($user)->authorize('manage', [Customer::class, $actor]);
            $this->checkVersion($customer, $input);
            $state = $input['state'] ?? null;
            if ($state === $customer->state) {
                return $customer;
            }
            if ($customer->state === 'archived' && $state !== 'active') {
                throw new Problem('lifecycle_conflict');
            }
            if ($state === 'archived' && $customer->projects()->where('organisation_id', $actor->organisation_id)
                ->where('state', '<>', 'archived')->exists()) {
                throw new Problem('lifecycle_conflict');
            }
            $this->update($actor, $customer, 'customer', Customer::FIELDS, $input);

            return $customer;
        });
    }

    /** @return array{Project, array}|null */
    public function createProject(User $user, Membership $membership, array $input): ?array
    {
        return DB::transaction(function () use ($user, $membership, $input): ?array {
            $actor = MembershipWriteLocks::workActor($user, $membership);
            Gate::forUser($user)->authorize('manage', [Project::class, $actor]);
            $customer = $this->lockCustomer($actor, $input['customerId'], shared: true);
            if ($customer->state === 'archived') {
                throw new Problem('lifecycle_conflict');
            }

            $project = new Project;
            $this->create($actor, $project, 'project', Project::FIELDS, $input);

            if (! $actor->role->grants('see_all_work')) {
                return null;
            }

            $project->setRelation('customer', $customer);

            return [$project, ProjectRollups::detail($project, $actor)];
        });
    }

    /** @return array{Project, array} */
    public function updateProject(User $user, Membership $membership, string $id, array $input): array
    {
        return DB::transaction(function () use ($user, $membership, $id, $input): array {
            $actor = MembershipWriteLocks::workActor($user, $membership);
            $query = Project::query()->visibleTo($actor);
            $project = (clone $query)->lock('for no key update')->findOrFail($id);
            if (! $actor->role->grants('see_all_work')) {
                $query->whereKey($id)->firstOrFail(['id']);
            }
            $project->setRelation('customer', $project->customer()->sharedLock()->firstOrFail(['id', 'name', 'state']));
            Gate::forUser($user)->authorize('manage', [Project::class, $actor]);
            $this->checkVersion($project, $input);
            $state = $input['state'] ?? null;
            if ($state !== $project->state) {
                $this->guardProjectUpdate($project, $input);
                $this->update($actor, $project, 'project', Project::FIELDS, $input);
            }

            return [$project, ProjectRollups::detail($project, $actor)];
        });
    }

    private function lockCustomer(Membership $actor, string $id, bool $shared = false): Customer
    {
        $query = Customer::query()->visibleTo($actor);
        $customer = (clone $query)->lock($shared ? 'for share' : 'for no key update')->findOrFail($id);
        if (! $actor->role->grants('see_all_work')) {
            $query->whereKey($id)->firstOrFail(['id']);
        }

        return $customer;
    }

    private function checkVersion(CanonicalModel $record, array $input): void
    {
        if ($record->version !== $input['version']) {
            throw new Problem('stale_version');
        }
    }

    private function guardProjectUpdate(Project $project, array $input): void
    {
        $state = $input['state'] ?? null;
        if ($project->customer->state === 'archived' || ($project->state === 'archived' && $state !== 'active')) {
            throw new Problem('lifecycle_conflict');
        }
        if ($state === 'archived' && $project->workOrders()->where('organisation_id', $project->organisation_id)
            ->whereNotIn('state', ['closed', 'cancelled'])->exists()) {
            throw new Problem('lifecycle_conflict');
        }
        if (isset($input['budgetMinor']) && (int) $input['budgetMinor'] < (int) $project->budget_minor
            && (int) $input['budgetMinor'] < ProjectRollups::committed($project)) {
            throw new Problem('budget_exceeded');
        }
    }

    private function create(Membership $actor, CanonicalModel $record, string $type, array $fields, array $input): void
    {
        $now = CarbonImmutable::now('UTC');
        $record->organisation_id = $actor->organisation_id;
        $record->created_at = $record->updated_at = $now;
        $after = [];
        foreach ($fields as $field => $column) {
            $record->$column = $input[$field] ?? $record->$column;
            $after[$field] = $record->$column;
        }
        $record->save();
        ActivityRecord::record($actor, 'created', $type, $record, $now, null, $after);
    }

    private function update(Membership $actor, CanonicalModel $record, string $type, array $fields, array $input): void
    {
        $before = $after = [];
        foreach ($fields as $field => $column) {
            if (array_key_exists($field, $input) && $input[$field] !== $record->$column) {
                $before[$field] = $record->$column;
                $after[$field] = $record->$column = $input[$field];
            }
        }
        if ($after) {
            $now = CarbonImmutable::now('UTC');
            $record->version++;
            $record->updated_at = $now;
            $record->save();
            $action = match ($after['state'] ?? null) {
                'active' => 'restored',
                'archived' => 'archived',
                default => 'updated',
            };
            ActivityRecord::record($actor, $action, $type, $record, $now, $before, $after);
        }
    }
}
