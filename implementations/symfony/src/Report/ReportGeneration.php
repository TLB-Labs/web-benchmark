<?php

declare(strict_types=1);

namespace App\Report;

use App\Directory\DirectoryLocks;
use App\Notification\NotificationWriter;
use App\Queue\AttemptDeadline;
use App\Queue\JobId;
use App\Storage\Objects;
use App\Work\WorkMutation;
use Doctrine\DBAL\Connection;
use RuntimeException;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

final readonly class ReportGeneration
{
    public function __construct(
        private Connection $database,
        private DirectoryLocks $locks,
        private ReportCsv $csv,
        private Objects $objects,
        private NotificationWriter $notifications,
    ) {
    }

    public function start(int $id, AttemptDeadline $deadline): ?int
    {
        return $this->database->transactional(function () use ($id, $deadline): ?int {
            $deadline->limitStatement($this->database);
            $attempt = $this->database->fetchOne("UPDATE reports SET state = 'running',
                attempt_number = attempt_number + 1, updated_at = clock_timestamp()
                WHERE id = ? AND state IN ('queued', 'running') AND attempt_number < 3 RETURNING attempt_number", [$id]);

            return $attempt === false ? null : (int) $attempt;
        });
    }

    public function exhausted(int $id): bool
    {
        return false !== $this->database->fetchOne("SELECT id FROM reports
            WHERE id = ? AND state = 'running' AND attempt_number = 3", [$id]);
    }

    #[AsMessageHandler]
    public function generate(GenerateReport $message, int $attempt, AttemptDeadline $deadline): void
    {
        $report = $this->database->transactional(function () use ($message, $deadline): array|false {
            $deadline->limitStatement($this->database);

            return $this->database->fetchAssociative('SELECT organisation_id, requester_membership_id,
                project_id, from_date, to_date, time_zone FROM reports WHERE id = ?', [$message->reportId]);
        });
        if ($report === false) {
            throw new RuntimeException('Report metadata is missing.');
        }

        $stream = tmpfile();
        if ($stream === false) {
            throw new RuntimeException('Could not open a report spool.');
        }
        try {
            $failure = null;
            $key = null;
            if ($this->csv->write($stream, $report, $deadline)) {
                rewind($stream);
                $key = 'reports/'.$report['organisation_id'].'/'.$message->reportId.'/'.JobId::generate().'.csv';
                $this->objects->write($key, $stream, 'text/csv; charset=utf-8', $deadline->remaining(...));
            } else {
                $failure = 'requester_ineligible';
            }
            $this->database->transactional(fn () => $this->publish($message->reportId, (int) $report['organisation_id'],
                $attempt, $key, $failure, $deadline));
        } finally {
            fclose($stream);
        }
    }

    public function failExhausted(int $id): void
    {
        $org = $this->database->fetchOne('SELECT organisation_id FROM reports WHERE id = ?', [$id]);
        if ($org !== false) {
            $this->publish($id, (int) $org, 3, null, 'generation_failed');
        }
    }

    private function publish(int $id, int $org, int $attempt, ?string $key, ?string $failure, ?AttemptDeadline $deadline = null): void
    {
        $deadline?->limitStatement($this->database);
        // Serialize eligibility for the terminal notification with membership changes.
        $this->locks->organisation($org, shared: true);
        $deadline?->limitStatement($this->database);
        $when = WorkMutation::now();
        $timestamp = $when->format('Y-m-d H:i:s.uP');
        $state = $failure === null ? 'ready' : 'failed';
        $member = $this->database->fetchOne("UPDATE reports SET state = ?, attempt_number = ?, finished_at = ?,
            updated_at = ?, object_key = ?, failure_code = ?
            WHERE organisation_id = ? AND id = ? AND state IN ('queued', 'running') AND attempt_number = ?
            RETURNING requester_membership_id",
            [$state, $attempt, $timestamp, $timestamp, $key, $failure, $org, $id, $attempt]);
        $deadline?->limitStatement($this->database);
        if ($member !== false && $this->database->fetchOne(
            "SELECT id FROM memberships WHERE organisation_id = ? AND id = ? AND state = 'active'", [$org, $member],
        )) {
            $this->notifications->report($org, (int) $member, $id, $state, $when);
        }
        $deadline?->limitStatement($this->database);
    }
}
