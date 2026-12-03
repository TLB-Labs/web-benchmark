<?php

declare(strict_types=1);

namespace App\Console;

use Doctrine\DBAL\Connection;
use Symfony\Component\Console\Attribute\AsCommand;
use Symfony\Component\Console\Output\OutputInterface;

#[AsCommand(name: 'app:queue:inspect', description: 'Report durable Messenger queue counts as JSON')]
final readonly class InspectQueue
{
    public function __construct(private Connection $database)
    {
    }

    public function __invoke(OutputInterface $output): int
    {
        $counts = array_fill_keys(['notifications', 'file-deletions', 'reports'], [
            'queued' => 0, 'running' => 0, 'scheduled_retries' => 0, 'terminal_failures' => 0,
        ]);
        $rows = $this->database->fetchAllAssociative("SELECT queue_name, COUNT(*) AS tally,
            COUNT(*) FILTER (WHERE delivered_at IS NOT NULL) AS running,
            COUNT(*) FILTER (WHERE delivered_at IS NULL AND available_at > now() AT TIME ZONE 'UTC') AS scheduled,
            COUNT(*) FILTER (WHERE delivered_at IS NULL AND available_at <= now() AT TIME ZONE 'UTC') AS queued
            FROM messenger_messages GROUP BY queue_name");
        foreach ($rows as $row) {
            $name = $row['queue_name'];
            if (isset($counts[$name])) {
                $counts[$name]['running'] = (int) $row['running'];
                $counts[$name]['scheduled_retries'] = (int) $row['scheduled'];
                $counts[$name]['queued'] = (int) $row['queued'];
            } elseif (str_starts_with($name, 'failed_') && isset($counts[substr($name, 7)])) {
                $counts[substr($name, 7)]['terminal_failures'] = (int) $row['tally'];
            }
        }
        $output->writeln(json_encode($counts, JSON_THROW_ON_ERROR));

        return 0;
    }
}
