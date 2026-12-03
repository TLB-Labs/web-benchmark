<?php

namespace App\Jobs;

use App\Actions\ReportAttempts;
use App\Models\Membership;
use App\Policies\ReportPolicy;
use App\Support\ReportCsv;
use App\Support\ReportObjects;
use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Queue\Queueable;
use Illuminate\Queue\Attributes\Timeout;
use Illuminate\Queue\Attributes\Tries;
use Illuminate\Support\Facades\DB;
use RuntimeException;

#[Timeout(ReportAttempts::LIMIT_SECONDS)]
#[Tries(ReportAttempts::MAX_STARTS)]
final class GenerateReport implements ShouldQueue
{
    use Queueable;

    public function __construct(public string $organisation, public string $reportId)
    {
        $this->onQueue('reports');
    }

    public function handle(ReportAttempts $attempts, ReportObjects $objects): void
    {
        $deadline = hrtime(true) + ReportAttempts::LIMIT_SECONDS * 1_000_000_000;
        $report = $attempts->start($this->organisation, $this->reportId, $this->attempts());
        if ($report === null) {
            return;
        }

        $stream = tmpfile();
        if ($stream === false) {
            throw new RuntimeException('Could not open a report spool.');
        }
        try {
            $eligible = DB::transaction(function () use ($report, $stream, $deadline): bool {
                DB::statement('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');
                ReportAttempts::boundTransaction($deadline);
                $requester = Membership::query()->with(['role.permissions', 'organisation'])
                    ->where('organisation_id', $report->organisation_id)->findOrFail($report->requester_membership_id);
                if (! ReportPolicy::eligible($requester)) {
                    return false;
                }

                ReportCsv::write($stream, $report, $requester);

                return true;
            });

            $objectKey = $eligible ? $objects->write($report, $stream) : null;
            $attempts->publish($report, $deadline, $objectKey);
        } finally {
            fclose($stream);
        }
    }
}
