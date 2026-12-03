<?php

namespace App\Jobs;

use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Queue\Queueable;
use Illuminate\Support\Facades\DB;

final class WriteNotifications implements ShouldQueue
{
    use Queueable;

    public function __construct(
        public string $organisation,
        public string $actor,
        public string $command,
        public string $occurredAt,
        public array $recipients,
    ) {
        $this->onQueue('notifications');
    }

    public function handle(): void
    {
        DB::transaction(function (): void {
            // Bound a blocked database call below the Horizon worker timeout.
            DB::statement("SET LOCAL statement_timeout = '120s'");
            foreach ($this->recipients as $recipient => $events) {
                $notification = DB::selectOne(<<<'SQL'
                    INSERT INTO notifications
                        (organisation_id, command_id, recipient_membership_id, actor_type, actor_membership_id, event_at)
                    VALUES (?, ?, ?, 'membership', ?, ?)
                    ON CONFLICT (organisation_id, command_id, recipient_membership_id) DO NOTHING
                    RETURNING id
                    SQL, [$this->organisation, $this->command, $recipient, $this->actor, $this->occurredAt]);

                if ($notification !== null) {
                    DB::table('notification_events')->insert(array_map(
                        fn ($event, $index) => $event + [
                            'organisation_id' => $this->organisation,
                            'notification_id' => $notification->id,
                            'position' => $index + 1,
                        ],
                        $events, array_keys($events),
                    ));
                }
            }
        });
    }
}
