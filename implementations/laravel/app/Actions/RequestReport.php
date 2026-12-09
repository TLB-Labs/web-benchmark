<?php

namespace App\Actions;

use App\Jobs\GenerateReport;
use App\Models\ActivityRecord;
use App\Models\Membership;
use App\Models\Project;
use App\Models\Report;
use App\Models\User;
use App\Support\MembershipWriteLocks;
use App\Support\Problem;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;

final class RequestReport
{
    public function __invoke(User $user, Membership $requester, string $key, array $criteria): array
    {
        return DB::transaction(function () use ($user, $requester, $key, $criteria): array {
            $requester = MembershipWriteLocks::workActor($user, $requester);
            Gate::authorize('viewAny', [Report::class, $requester]);

            $project = $criteria['projectId'] ?? null;
            if ($project !== null) {
                Project::query()->visibleTo($requester)->findOrFail($project);
            }

            // Serialize idempotency checks for this requester without blocking foreign-key checks.
            Membership::query()->lock('for no key update')->findOrFail($requester->id, ['id']);
            $report = Report::query()->forRequester($requester)->where('idempotency_key', $key)->first();
            if ($report !== null) {
                if ($report->from_date !== $criteria['fromDate'] || $report->to_date !== $criteria['toDate']
                    || $report->project_id !== $project) {
                    throw new Problem('idempotency_key_conflict');
                }

                return [$report, 200];
            }

            $now = CarbonImmutable::now('UTC');
            $report = new Report;
            $report->forceFill([
                'organisation_id' => $requester->organisation_id,
                'requester_membership_id' => $requester->id,
                'idempotency_key' => $key,
                'from_date' => $criteria['fromDate'],
                'to_date' => $criteria['toDate'],
                'project_id' => $project,
                'time_zone' => $requester->organisation->time_zone,
                'created_at' => $now,
                'updated_at' => $now,
            ])->save();

            ActivityRecord::record($requester, 'requested', 'report', $report, $now, null, $report->requestValues());
            GenerateReport::dispatch((string) $report->organisation_id, (string) $report->id)->afterCommit();

            return [$report, 202];
        });
    }
}
