<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

final readonly class TaskInput extends WorkPayload
{
    public static function fields(Fields $fields): array
    {
        return [
            'title' => Fields::name(160),
            'position' => Fields::integer(1, 1000000),
            'estimatedMinutes' => Fields::integer(0, 525600),
            'hourlyRateMinor' => Fields::amount(1000000000),
            'description' => new Optional(Fields::nullable(Fields::multiline(4000))),
            'assigneeId' => new Optional(Fields::nullable(Fields::id())),
            'scheduledStart' => new Optional(Fields::nullable(Fields::instant())),
            'scheduledEnd' => new Optional(Fields::nullable(Fields::instant())),
        ];
    }
}
