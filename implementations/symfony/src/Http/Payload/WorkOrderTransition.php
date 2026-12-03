<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;

final readonly class WorkOrderTransition implements Payload
{
    public function __construct(
        public int $version,
        public string $action,
        public ?string $reason = null,
        public array $taskIds = [],
    ) {
    }

    public static function fields(Fields $fields, mixed $action = null): array
    {
        return [
            'version' => Fields::version(),
            'action' => Fields::choice(WorkOrder::ACTIONS),
        ] + match ($action) {
            'cancel' => ['reason' => Fields::multiline(500)],
            'refuse_sign_off' => ['reason' => Fields::multiline(500), 'taskIds' => Fields::distinctIds()],
            default => [],
        };
    }
}
