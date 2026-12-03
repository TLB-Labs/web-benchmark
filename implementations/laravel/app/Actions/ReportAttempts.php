<?php

namespace App\Actions;

use App\Models\Membership;
use App\Models\Notification;
use App\Models\NotificationEvent;
use App\Models\Report;
use Carbon\CarbonImmutable;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Str;
use RuntimeException;

final class ReportAttempts
{
    public const LIMIT_SECONDS = 120;
    public const MAX_STARTS = 3;

    public function start(string $organisation, string $id, int $attempt): ?Report
    {
        $query = $this->unfinished($organisation, $id);
        $started = (clone $query)->where('attempt_number', '<', $attempt)->update([
            'state' => 'running',
            'attempt_number' => $attempt,
            'updated_at' => CarbonImmutable::now('UTC')->format('Y-m-d H:i:s.uP'),
        ]);

        return $started === 0 ? null : $query->where('attempt_number', $attempt)->first();
    }

    public function publish(Report $report, int $deadline, ?string $objectKey): void
    {
        DB::transaction(function () use ($report, $deadline, $objectKey): void {
            self::boundTransaction($deadline);
            $current = $this->unfinished((string) $report->organisation_id, (string) $report->id)
                ->where('attempt_number', $report->attempt_number)->lockForUpdate()->first();
            if ($current !== null) {
                $this->finish($current, $objectKey, $objectKey === null ? 'requester_ineligible' : null);
                self::remainingMilliseconds($deadline);
            }
        });
    }

    /** Called inside the transaction that records terminal queue failure. */
    public function fail(string $organisation, string $id): void
    {
        $report = $this->unfinished($organisation, $id)->lockForUpdate()->first();
        if ($report !== null) {
            $this->finish($report, null, 'generation_failed');
        }
    }

    private function unfinished(string $organisation, string $id): Builder
    {
        return Report::query()->where('organisation_id', $organisation)->whereKey($id)
            ->whereIn('state', ['queued', 'running']);
    }

    private function finish(Report $report, ?string $objectKey, ?string $failure): void
    {
        $active = Membership::query()->where('organisation_id', $report->organisation_id)
            ->whereKey($report->requester_membership_id)->sharedLock()->firstOrFail()->state === 'active';
        $now = CarbonImmutable::now('UTC');
        $report->forceFill([
            'state' => $failure === null ? 'ready' : 'failed',
            'object_key' => $objectKey,
            'failure_code' => $failure,
            'finished_at' => $now,
            'updated_at' => $now,
        ])->save();

        if ($active) {
            $notification = Notification::forceCreate([
                'organisation_id' => $report->organisation_id,
                'recipient_membership_id' => $report->requester_membership_id,
                'actor_type' => 'worker',
                'command_id' => (string) Str::uuid(),
                'report_id' => $report->id,
                'event_at' => $now,
                'created_at' => $now,
                'updated_at' => $now,
            ]);
            NotificationEvent::forceCreate([
                'organisation_id' => $report->organisation_id,
                'notification_id' => $notification->id,
                'position' => 1,
                'event' => $failure === null ? 'report_ready' : 'report_failed',
                'record_type' => 'report',
                'record_id' => $report->id,
                'created_at' => $now,
                'updated_at' => $now,
            ]);
        }
    }

    public static function boundTransaction(int $deadline): void
    {
        $milliseconds = self::remainingMilliseconds($deadline);
        DB::statement("SET LOCAL transaction_timeout = '$milliseconds ms'");
    }

    private static function remainingMilliseconds(int $deadline): int
    {
        $remaining = intdiv($deadline - hrtime(true), 1_000_000);
        if ($remaining <= 0) {
            throw new RuntimeException('Report attempt deadline exceeded.');
        }

        return $remaining;
    }
}
