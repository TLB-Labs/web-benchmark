<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;

final class WorkOrderInput extends Changes
{
    #[Field('string', [new Assert\Callback([Wire::class, 'id'])])]
    public mixed $projectId = Missing::Value;

    #[Text(160)]
    public mixed $title = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])])]
    public mixed $ownerId = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: WorkOrder::PRIORITIES)], optional: true)]
    public mixed $priority = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'date'])], optional: true, nullable: true)]
    public mixed $dueDate = Missing::Value;

    #[Text(4000, optional: true, nullable: true, multiline: true)]
    public mixed $description = Missing::Value;
}
