<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class TaskPatch extends Patch
{
    #[Text(160, optional: true)]
    public mixed $title = Missing::Value;

    #[Number(1, 1000000, optional: true)]
    public mixed $position = Missing::Value;

    #[Number(0, 525600, optional: true)]
    public mixed $estimatedMinutes = Missing::Value;

    #[Number(0, 1000000000, asString: true, optional: true)]
    public mixed $hourlyRateMinor = Missing::Value;

    #[Text(4000, optional: true, nullable: true, multiline: true)]
    public mixed $description = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true, nullable: true)]
    public mixed $assigneeId = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'instant'])], optional: true, nullable: true)]
    public mixed $scheduledStart = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'instant'])], optional: true, nullable: true)]
    public mixed $scheduledEnd = Missing::Value;
}
