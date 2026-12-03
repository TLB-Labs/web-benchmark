<?php

namespace App\Support;

use App\Models\Membership;
use App\Models\Report;
use App\Models\Task;
use App\Models\WorkOrder;
use Illuminate\Database\Query\JoinClause;
use RuntimeException;

final class ReportCsv
{
    private const BATCH_SIZE = 2000;
    private const HEADER = 'customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,'
        .'task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency';

    /** Write within the same repeatable-read snapshot as the eligibility check. */
    public static function write($stream, Report $report, Membership $requester): void
    {
        self::writeLine($stream, self::HEADER);
        $orders = WorkOrder::query()->visibleTo($requester)->where('work_orders.state', 'closed');
        if ($report->project_id !== null) {
            $orders->where('work_orders.project_id', $report->project_id);
        }

        // The local date predicate is exact even across offset transitions at midnight.
        // UTC bounds widened by a day let PostgreSQL narrow the closed-time scan first.
        $estimated = Task::ESTIMATED_VALUE;
        $actual = Task::ACTUAL_VALUE;
        $rows = $orders->toBase()
            ->whereRaw("work_orders.closed_at >= ((?::date - 1)::timestamp AT TIME ZONE 'UTC')", [$report->from_date])
            ->whereRaw("work_orders.closed_at < ((?::date + 2)::timestamp AT TIME ZONE 'UTC')", [$report->to_date])
            ->whereRaw('timezone(?, work_orders.closed_at)::date BETWEEN ? AND ?', [
                $report->time_zone, $report->from_date, $report->to_date,
            ])
            ->join('projects', fn (JoinClause $join) => $join->on('projects.id', 'work_orders.project_id')
                ->on('projects.organisation_id', 'work_orders.organisation_id'))
            ->join('customers', fn (JoinClause $join) => $join->on('customers.id', 'projects.customer_id')
                ->on('customers.organisation_id', 'projects.organisation_id'))
            ->join('tasks', fn (JoinClause $join) => $join->on('tasks.work_order_id', 'work_orders.id')
                ->on('tasks.organisation_id', 'work_orders.organisation_id')->where('tasks.state', 'done'))
            ->leftJoin('memberships', fn (JoinClause $join) => $join->on('memberships.id', 'tasks.assignee_membership_id')
                ->on('memberships.organisation_id', 'tasks.organisation_id'))
            ->leftJoin('users', 'users.id', '=', 'memberships.user_id')
            ->select(
                'customers.name AS customer_name', 'projects.name AS project_name', 'work_orders.number',
                'work_orders.title AS work_order_title', 'tasks.title AS task_title', 'tasks.position',
                'users.name AS assignee_name', 'tasks.estimated_minutes', 'tasks.actual_minutes',
            )
            ->selectRaw("timezone(?, work_orders.closed_at)::date AS closed_date,
                tasks.id::text AS task_id, $estimated AS estimated_value, $actual AS actual_value", [$report->time_zone])
            ->orderBy('work_orders.number')->orderBy('tasks.position')->orderByRaw('tasks.id::text COLLATE "C"')
            ->limit(self::BATCH_SIZE);

        $last = null;
        do {
            $page = clone $rows;
            if ($last !== null) {
                $page->whereRaw('(work_orders.number, tasks.position, tasks.id::text COLLATE "C") > (?, ?, ?)',
                    [$last->number, $last->position, $last->task_id]);
            }
            $batch = $page->get();
            foreach ($batch as $row) {
                self::writeLine($stream, implode(',', [
                    self::text($row->customer_name), self::text($row->project_name),
                    $row->number, self::text($row->work_order_title), $row->closed_date,
                    self::text($row->task_title), $row->position, self::text($row->assignee_name ?? ''),
                    $row->estimated_minutes, $row->actual_minutes, $row->estimated_value,
                    $row->actual_value, $requester->organisation->currency,
                ]));
            }
            $last = $batch->last();
        } while ($batch->count() === self::BATCH_SIZE);
    }

    private static function text(string $value): string
    {
        if ($value !== '' && str_contains("=+-@\t\r", $value[0])) {
            $value = "'".$value;
        }

        return strpbrk($value, ",\"\r\n") === false ? $value : '"'.str_replace('"', '""', $value).'"';
    }

    private static function writeLine($stream, string $line): void
    {
        $bytes = $line."\r\n";
        if (fwrite($stream, $bytes) !== strlen($bytes)) {
            throw new RuntimeException('Could not spool report CSV.');
        }
    }
}
