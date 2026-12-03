<?php

namespace App\Actions;

use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Models\Role;
use App\Models\User;
use App\Support\MembershipWriteLocks;
use App\Support\Problem;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class ManageMemberships
{
    public function create(User $user, string $organisationId, array $input): Membership
    {
        return DB::transaction(function () use ($user, $organisationId, $input): Membership {
            $email = $input['email'];
            MembershipWriteLocks::email($email);
            MembershipWriteLocks::organisation($organisationId);

            $actor = Membership::activeFor($user, $organisationId);
            $gate = Gate::forUser($user);
            $gate->authorize('create', [Membership::class, $actor]);
            $role = $this->role($organisationId, $input['roleId']);
            $gate->authorize('create', [Membership::class, $actor, $role]);

            $linkedUser = User::whereRaw('lower(btrim(email) COLLATE "C") = ?', [$email])->first();
            $existing = Membership::where('organisation_id', $organisationId)
                ->where(function ($query) use ($email, $linkedUser) {
                    $query->where('state', 'invited')
                        ->whereRaw('lower(btrim(invited_email) COLLATE "C") = ?', [$email]);
                    if ($linkedUser !== null) {
                        $query->orWhere('user_id', $linkedUser->id);
                    }
                })->exists();
            if ($existing) {
                throw new Problem('duplicate_membership');
            }

            $now = CarbonImmutable::now('UTC');
            $membership = new Membership([
                'organisation_id' => $organisationId, 'role_id' => $role->id,
                'user_id' => $linkedUser?->id, 'invited_email' => $linkedUser === null ? $email : null,
                'state' => $linkedUser === null ? 'invited' : 'active',
            ]);
            $membership->created_at = $membership->updated_at = $now;
            $membership->save();
            $membership->setRelation('role', $role)->setRelation('user', $linkedUser);
            $role->markHeld();

            ActivityRecord::record($actor, 'created', 'membership', $membership, $now, null, [
                'userId' => $linkedUser === null ? null : (string) $linkedUser->id,
                'name' => $linkedUser?->name, 'email' => $email,
                'roleId' => (string) $role->id, 'state' => $membership->state,
            ]);

            return $membership;
        });
    }

    public function update(User $user, string $organisationId, string $id, array $input): array
    {
        return DB::transaction(function () use ($user, $organisationId, $id, $input): array {
            MembershipWriteLocks::organisation($organisationId);
            $actor = Membership::activeFor($user, $organisationId);
            $target = Membership::where('organisation_id', $organisationId)->with(['role.permissions', 'user'])
                ->lockForUpdate()->findOrFail($id);
            $gate = Gate::forUser($user);
            $gate->authorize('update', [$target, $actor]);
            $role = isset($input['roleId']) ? $this->role($organisationId, $input['roleId']) : $target->role;
            $gate->authorize('update', [$target, $actor, $role]);

            if ($target->version !== $input['version']) {
                throw new Problem('stale_version');
            }
            $state = $input['state'] ?? $target->state;
            if (($target->state === 'invited' && isset($input['state']))
                || ($target->state === 'active' && $state === 'suspended' && $this->hasUnfinishedWork($target))) {
                throw new Problem('lifecycle_conflict');
            }
            if ($target->state === 'active' && $target->role->is_administrator
                && ($state !== 'active' || ! $role->is_administrator)
                && ! $this->hasAnotherAdministrator($target)) {
                throw new Problem('last_administrator');
            }

            $before = $after = [];
            if ($target->role_id !== $role->id) {
                $before['roleId'] = (string) $target->role_id;
                $after['roleId'] = (string) $role->id;
                $target->role()->associate($role);
                $role->markHeld();
            }
            if ($target->state !== $state) {
                $before['state'] = $target->state;
                $after['state'] = $target->state = $state;
            }
            if ($after) {
                $now = CarbonImmutable::now('UTC');
                $target->version++;
                $target->updated_at = $now;
                $target->save();
                $action = match ($after['state'] ?? null) {
                    'suspended' => 'suspended',
                    'active' => 'resumed',
                    default => 'updated',
                };
                ActivityRecord::record($actor, $action, 'membership', $target, $now, $before, $after);
            }

            $viewer = $actor->id === $target->id ? $target : $actor;

            return [$target, $viewer->state === 'active', $viewer->role->grants('manage_memberships')];
        });
    }

    private function role(string $organisationId, string $id): Role
    {
        return Role::where('organisation_id', $organisationId)->with('permissions')->findOrFail($id);
    }

    private function hasUnfinishedWork(Membership $target): bool
    {
        return DB::table('tasks')->where('organisation_id', $target->organisation_id)
            ->where('assignee_membership_id', $target->id)->whereIn('state', ['to_do', 'in_progress', 'blocked'])->exists()
            || DB::table('work_orders')->where('organisation_id', $target->organisation_id)
                ->where('owner_membership_id', $target->id)->whereNotIn('state', ['closed', 'cancelled'])->exists();
    }

    private function hasAnotherAdministrator(Membership $target): bool
    {
        return Membership::where('organisation_id', $target->organisation_id)
            ->where('role_id', $target->role_id)->where('state', 'active')
            ->whereKeyNot($target->id)->exists();
    }
}
