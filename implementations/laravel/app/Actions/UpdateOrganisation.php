<?php

namespace App\Actions;

use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Models\Organisation;
use App\Models\User;
use App\Support\Problem;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class UpdateOrganisation
{
    public function update(User $user, Membership $membership, array $input): Organisation
    {
        return DB::transaction(function () use ($user, $membership, $input): Organisation {
            // Organisation settings and future membership and grant commands
            // share this lock so writes can recheck authorisation at commit.
            $organisation = Organisation::lockForUpdate()->findOrFail($membership->organisation_id);
            $actor = Membership::activeFor($user, (string) $organisation->id);
            Gate::forUser($user)->authorize('update', [$organisation, $actor]);
            if ($organisation->version !== $input['version']) {
                throw new Problem('stale_version');
            }

            $before = $after = [];
            foreach (['name' => 'name', 'timeZone' => 'time_zone'] as $field => $column) {
                if (array_key_exists($field, $input) && $input[$field] !== $organisation->$column) {
                    $before[$field] = $organisation->$column;
                    $after[$field] = $organisation->$column = $input[$field];
                }
            }
            if ($after) {
                $now = CarbonImmutable::now('UTC');
                $organisation->version++;
                $organisation->updated_at = $now;
                $organisation->save();
                ActivityRecord::record($actor, 'updated', 'organisation', $organisation, $now, $before, $after);
            }

            return $organisation;
        });
    }
}
