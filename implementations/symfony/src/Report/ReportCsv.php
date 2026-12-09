<?php

declare(strict_types=1);

namespace App\Report;

use App\Directory\DirectoryRepository;
use App\Doctrine\ReadSnapshot;
use App\Entity\MembershipState;
use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Queue\AttemptDeadline;
use App\Work\WorkRepository;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\DBAL\Connection;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\QueryBuilder;
use RuntimeException;
use SortDirection;

final readonly class ReportCsv
{
    private const HEADER = 'customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,'
        .'task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency';
    private const BATCH_SIZE = 500;

    public function __construct(
        private ReadSnapshot $snapshot,
        private DirectoryRepository $directory,
        private WorkRepository $work,
        private EntityManagerInterface $entities,
        private Connection $database,
    ) {
    }

    /** @param resource $stream @return bool Whether the requester is eligible in this snapshot. */
    public function write($stream, array $report, AttemptDeadline $deadline): bool
    {
        // Messenger's keepalive updates its reservation on this connection.
        return $this->snapshot->read(function () use ($stream, $report, $deadline): bool {
            $deadline->limitStatement($this->database);
            $requester = $this->directory->membership((int) $report['organisation_id'], (int) $report['requester_membership_id']);
            $permissions = $requester->role->permissions();
            if ($requester->state !== MembershipState::Active || !in_array(PermissionName::SeeReports->value, $permissions, true)) {
                return false;
            }
            $organisation = $this->entities->find(Organisation::class, $requester->organisationId);
            self::line($stream, self::HEADER);
            $this->rows($stream, $report, $organisation->currency, $this->work->reportTasks($requester), $deadline);

            return true;
        }, allowWrites: true);
    }

    /** @param resource $stream */
    private function rows($stream, array $report, string $currency, QueryBuilder $query, AttemptDeadline $deadline): void
    {
        $utc = new DateTimeZone('UTC');
        $zone = new DateTimeZone($report['time_zone']);
        // Bound the indexed closed-time scan in UTC, then test the precise local
        // date, including zones that skipped or repeated local times at midnight.
        $end = (new DateTimeImmutable($report['to_date'], $utc))->modify('+2 days');
        $query->select(
            'customer.name AS customerName', 'project.name AS projectName',
            'work.number AS workNumber', 'work.title AS workTitle', 'work.closedAt AS closedAt',
            'task.title AS taskTitle', 'task.position AS taskPosition', 'assigneeUser.name AS assigneeName',
            'task.estimatedMinutes AS estimatedMinutes', 'task.actualMinutes AS actualMinutes', 'task.hourlyRateMinor AS rate',
            'PUBLIC_ID(task.id) AS taskId',
        )->andWhere('work.closedAt < :end')->setParameter('end', $end, 'precise_timestamp')
            ->orderBy('work.number', SortDirection::Ascending)->addOrderBy('task.position', SortDirection::Ascending)->addOrderBy('taskId', SortDirection::Ascending)
            ->setMaxResults(self::BATCH_SIZE);
        if ($report['from_date'] > '0001-01-01') {
            // PostgreSQL dates have no year zero, so omit the coarse lower
            // bound for the least representable contract date.
            $start = (new DateTimeImmutable($report['from_date'], $utc))->modify('-1 day');
            $query->andWhere('work.closedAt >= :start')->setParameter('start', $start, 'precise_timestamp');
        }
        if ($report['project_id'] !== null) {
            $query->andWhere('project.id = :projectId')->setParameter('projectId', (int) $report['project_id']);
        }

        $last = null;
        do {
            $deadline->limitStatement($this->database);
            $page = clone $query;
            if ($last !== null) {
                $page->andWhere('work.number > :number OR (work.number = :number AND
                    (task.position > :position OR (task.position = :position AND PUBLIC_ID(task.id) > :taskId)))')
                    ->setParameter('number', $last['workNumber'])->setParameter('position', $last['taskPosition'])
                    ->setParameter('taskId', $last['taskId']);
            }
            $rows = $page->getQuery()->getArrayResult();
            foreach ($rows as $row) {
                $last = $row;
                $day = $row['closedAt']->setTimezone($zone)->format('Y-m-d');
                if ($day < $report['from_date'] || $day > $report['to_date']) {
                    continue;
                }
                self::line($stream, implode(',', [
                    self::text($row['customerName']), self::text($row['projectName']),
                    $row['workNumber'], self::text($row['workTitle']), $day, self::text($row['taskTitle']),
                    $row['taskPosition'], self::text($row['assigneeName'] ?? ''),
                    $row['estimatedMinutes'], $row['actualMinutes'],
                    intdiv($row['estimatedMinutes'] * $row['rate'] + 30, 60),
                    intdiv($row['actualMinutes'] * $row['rate'] + 30, 60), $currency,
                ]));
            }
        } while (count($rows) === self::BATCH_SIZE);
    }

    private static function text(string $value): string
    {
        if ($value !== '' && str_contains("=+-@\t\r", $value[0])) {
            $value = "'".$value;
        }

        return strpbrk($value, ",\"\r\n") === false ? $value : '"'.str_replace('"', '""', $value).'"';
    }

    /** @param resource $stream */
    private static function line($stream, string $line): void
    {
        $bytes = $line."\r\n";
        if (fwrite($stream, $bytes) !== strlen($bytes)) {
            throw new RuntimeException('Could not spool report CSV.');
        }
    }
}
