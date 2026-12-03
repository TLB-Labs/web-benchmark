<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\Task;

final readonly class TaskTransition implements Payload
{
    public function __construct(
        public int $version,
        public string $action,
        public ?string $reason = null,
        public ?int $actualMinutes = null,
    ) {
    }

    public static function fields(Fields $fields, mixed $action = null): array
    {
        return [
            'version' => Fields::version(),
            'action' => Fields::choice(Task::ACTIONS),
        ] + match ($action) {
            'block', 'cancel' => ['reason' => Fields::multiline(500)],
            'finish' => ['actualMinutes' => Fields::integer(0, 525600)],
            default => [],
        };
    }
}
