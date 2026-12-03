<?php

final class ProbeEvents
{
    public static function connection(): PDO
    {
        return new PDO('pgsql:host=pg;dbname=probe', 'probe', 'probe');
    }

    public static function run(string $key, int $seconds, bool $fail, bool $durableAttempts = false): void
    {
        $db = self::connection();
        $host = getenv('HOSTNAME');
        $start = $db->prepare($durableAttempts ? 'select probe_claim(?, ?, 3)' : 'select probe_start(?, ?)');
        $start->execute([$key, $host]);
        $attempt = (int) $start->fetchColumn();
        if ($durableAttempts && $attempt === 0) {
            throw new Symfony\Component\Messenger\Exception\UnrecoverableMessageHandlingException('attempt budget exhausted');
        }
        if ($attempt === 1 || $key === 'crash-budget') {
            // SIGALRM keepalive and SIGTERM can interrupt an individual sleep.
            $deadline = hrtime(true) + $seconds * 1_000_000_000;
            while (($remaining = $deadline - hrtime(true)) > 0) {
                time_nanosleep(intdiv($remaining, 1_000_000_000), $remaining % 1_000_000_000);
            }
        }

        $db->prepare('select probe_event(?, ?, ?)')->execute([$key, $host, $fail ? 'error' : 'finish']);
        if ($fail) {
            if ($durableAttempts && $attempt === 3) {
                throw new Symfony\Component\Messenger\Exception\UnrecoverableMessageHandlingException('third attempt failed');
            }
            throw new RuntimeException('synthetic failure');
        }
    }
}
