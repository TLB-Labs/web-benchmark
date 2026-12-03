<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints\Optional;

final readonly class WorkOrderInput extends WorkPayload
{
    public static function fields(Fields $fields): array
    {
        return [
            'projectId' => Fields::id(),
            'title' => Fields::name(160),
            'ownerId' => Fields::id(),
            'priority' => new Optional(Fields::choice(WorkOrder::PRIORITIES)),
            'dueDate' => new Optional(Fields::nullable(Fields::date())),
            'description' => new Optional(Fields::nullable(Fields::multiline(4000))),
        ];
    }
}
