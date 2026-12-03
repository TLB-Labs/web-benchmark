<?php

namespace App\Actions;

use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Models\Organisation;
use App\Models\Permission;
use App\Models\Role;
use App\Models\User;
use App\Support\MembershipWriteLocks;
use App\Support\Problem;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Hash;

final class RegisterUser
{
    private const STARTING_GRANTS = [
        'Administrator' => null,
        'Manager' => [
            'manage_customers', 'manage_projects', 'see_all_work', 'manage_work_orders',
            'approve_work_orders', 'sign_off_work_orders', 'own_work_orders', 'be_assigned_tasks',
            'contribute', 'see_activity_log', 'see_reports',
        ],
        'Technician' => ['be_assigned_tasks', 'contribute'],
        'Viewer' => ['see_all_work', 'see_reports'],
    ];

    public function register(array $input): User
    {
        return DB::transaction(function () use ($input): User {
            $email = $input['email'];
            MembershipWriteLocks::email($email);
            $pending = Membership::query()->where('state', 'invited')
                ->whereRaw('lower(btrim(invited_email) COLLATE "C") = ?', [$email]);

            $this->rejectDuplicate($email);
            $organisations = (clone $pending)->orderBy('organisation_id')->pluck('organisation_id');
            $error = match (true) {
                $organisations->isEmpty() && ! isset($input['organisation']) => 'required',
                $organisations->isNotEmpty() && isset($input['organisation']) => 'invalid_combination',
                default => null,
            };
            if ($error !== null) {
                throw new Problem('validation_failed', [Problem::field('body', '/organisation', $error)]);
            }

            $passwordHash = Hash::make($input['password']);
            // Every membership write takes the organisation lock before the membership row.
            foreach ($organisations as $organisationId) {
                MembershipWriteLocks::organisation($organisationId);
            }
            $invitations = $organisations->isEmpty()
                ? collect()
                : $pending->with('role')->orderBy('id')->lockForUpdate()->get();

            $now = CarbonImmutable::now('UTC');
            $user = new User(['name' => $input['name'], 'email' => $email, 'password_hash' => $passwordHash]);
            $user->created_at = $user->updated_at = $now;
            $user->save();

            if ($invitations->isEmpty()) {
                $this->createOrganisation($user, $input['organisation'], $now);
            }

            foreach ($invitations as $membership) {
                $before = ['userId' => null, 'name' => null, 'state' => 'invited'];
                $membership->user_id = $user->id;
                $membership->invited_email = null;
                $membership->state = 'active';
                $membership->version++;
                $membership->updated_at = $now;
                $membership->save();
                $membership->role->markHeld();
                ActivityRecord::record($membership, 'activated', 'membership', $membership, $now,
                    $before, ['userId' => (string) $user->id, 'name' => $user->name, 'state' => 'active']);
            }

            return $user;
        });
    }

    private function rejectDuplicate(string $email): void
    {
        if (User::whereRaw('lower(btrim(email) COLLATE "C") = ?', [$email])->exists()) {
            throw new Problem('duplicate_email');
        }
    }

    private function createOrganisation(User $user, array $settings, CarbonImmutable $now): void
    {
        $organisation = new Organisation([
            'name' => $settings['name'], 'currency' => $settings['currency'], 'time_zone' => $settings['timeZone'],
        ]);
        $organisation->created_at = $organisation->updated_at = $now;
        $organisation->save();

        DB::table('work_order_counters')->insert([
            'organisation_id' => $organisation->id, 'created_at' => $now->format('Y-m-d H:i:s.uP'),
            'updated_at' => $now->format('Y-m-d H:i:s.uP'),
        ]);
        $permissions = Permission::orderBy('id')->pluck('id', 'name');
        $roles = [];
        foreach (self::STARTING_GRANTS as $name => $grants) {
            $names = $grants ?? $permissions->keys()->all();
            $role = new Role([
                'organisation_id' => $organisation->id, 'name' => $name,
                'is_administrator' => $grants === null, 'ever_held' => $grants === null,
            ]);
            $role->created_at = $role->updated_at = $now;
            $role->save();
            $timestamp = $now->format('Y-m-d H:i:s.uP');
            $role->permissions()->attach($permissions->only($names)->values()->all(), [
                'organisation_id' => $organisation->id, 'created_at' => $timestamp, 'updated_at' => $timestamp,
            ]);
            $roles[] = [$role, $names];
        }

        $administrator = new Membership([
            'organisation_id' => $organisation->id, 'user_id' => $user->id,
            'role_id' => $roles[0][0]->id, 'state' => 'active',
        ]);
        $administrator->created_at = $administrator->updated_at = $now;
        $administrator->save();

        ActivityRecord::record($administrator, 'created', 'organisation', $organisation, $now, null, $settings);
        foreach ($roles as [$role, $names]) {
            ActivityRecord::record($administrator, 'created', 'role', $role, $now, null, [
                'name' => $role->name, 'permissions' => $names,
            ]);
        }
        ActivityRecord::record($administrator, 'created', 'membership', $administrator, $now, null, [
            'userId' => (string) $user->id, 'name' => $user->name, 'email' => $user->email,
            'roleId' => (string) $administrator->role_id, 'state' => 'active',
        ]);
    }
}
