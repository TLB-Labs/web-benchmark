<?php

namespace App\Actions;

use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Models\Permission;
use App\Models\Role;
use App\Models\User;
use App\Support\MembershipWriteLocks;
use App\Support\Problem;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class ManageRoles
{
    public function create(User $user, string $organisationId, array $input): Role
    {
        return DB::transaction(function () use ($user, $organisationId, $input): Role {
            MembershipWriteLocks::organisation($organisationId);
            $actor = Membership::activeFor($user, $organisationId);
            Gate::forUser($user)->authorize('create', [Role::class, $actor, $input['permissions']]);
            $this->ensureUniqueName($organisationId, $input['name']);

            $now = CarbonImmutable::now('UTC');
            $role = new Role(['organisation_id' => $organisationId, 'name' => $input['name']]);
            $role->created_at = $role->updated_at = $now;
            $role->save();
            $this->setPermissions($role, $input['permissions'], $now);
            ActivityRecord::record($actor, 'created', 'role', $role, $now, null, [
                'name' => $role->name, 'permissions' => $role->permissionNames(),
            ]);

            return $role;
        });
    }

    public function update(User $user, string $organisationId, string $id, array $input): Role
    {
        return DB::transaction(function () use ($user, $organisationId, $id, $input): Role {
            MembershipWriteLocks::organisation($organisationId);
            $actor = Membership::activeFor($user, $organisationId);
            $role = $this->role($organisationId, $id);
            Gate::forUser($user)->authorize('update', [$role, $actor, $input['permissions'] ?? []]);
            $this->checkVersion($role, $input['version']);
            if ($role->is_administrator) {
                throw new Problem('lifecycle_conflict');
            }

            $before = $after = [];
            if (isset($input['name']) && $input['name'] !== $role->name) {
                $this->ensureUniqueName($organisationId, $input['name'], $role->id);
                $before['name'] = $role->name;
                $after['name'] = $role->name = $input['name'];
            }

            $now = CarbonImmutable::now('UTC');
            $current = $role->permissionNames();
            if (isset($input['permissions']) && (array_diff($current, $input['permissions'])
                || array_diff($input['permissions'], $current))) {
                $before['permissions'] = $current;
                $this->setPermissions($role, $input['permissions'], $now);
                $after['permissions'] = $role->permissionNames();
            }
            if ($after) {
                $role->version++;
                $role->updated_at = $now;
                $role->save();
                ActivityRecord::record($actor, 'updated', 'role', $role, $now, $before, $after);
            }

            return $role;
        });
    }

    public function delete(User $user, string $organisationId, string $id, int $version): void
    {
        DB::transaction(function () use ($user, $organisationId, $id, $version): void {
            MembershipWriteLocks::organisation($organisationId);
            $actor = Membership::activeFor($user, $organisationId);
            $role = $this->role($organisationId, $id);
            Gate::forUser($user)->authorize('delete', [$role, $actor]);
            $this->checkVersion($role, $version);
            if ($role->is_administrator || $role->ever_held
                || Membership::where('organisation_id', $organisationId)->where('role_id', $id)->exists()) {
                throw new Problem('lifecycle_conflict');
            }

            $now = CarbonImmutable::now('UTC');
            ActivityRecord::record($actor, 'deleted', 'role', $role, $now, [
                'name' => $role->name, 'permissions' => $role->permissionNames(),
            ], null);
            $role->delete();
        });
    }

    private function role(string $organisationId, string $id): Role
    {
        return Role::where('organisation_id', $organisationId)->with('permissions')->findOrFail($id);
    }

    private function checkVersion(Role $role, int $version): void
    {
        if ($role->version !== $version) {
            throw new Problem('stale_version');
        }
    }

    private function ensureUniqueName(string $organisationId, string $name, ?int $except = null): void
    {
        $query = Role::where('organisation_id', $organisationId)
            ->whereRaw('lower(btrim(name) COLLATE "C") = ?', [strtolower($name)]);
        if ($except !== null) {
            $query->whereKeyNot($except);
        }
        if ($query->exists()) {
            throw new Problem('duplicate_name');
        }
    }

    private function setPermissions(Role $role, array $names, CarbonImmutable $now): void
    {
        $ids = Permission::whereIn('name', $names)->pluck('id');
        // Preserve the pivot timestamps of grants that survive the edit.
        $timestamp = $now->format('Y-m-d H:i:s.uP');
        $new = $ids->diff($role->permissions->modelKeys());
        $role->permissions()->sync($ids->mapWithKeys(fn ($id) => [
            $id => $new->contains($id) ? [
                'organisation_id' => $role->organisation_id, 'created_at' => $timestamp, 'updated_at' => $timestamp,
            ] : [],
        ])->all());
        $role->load('permissions');
    }
}
