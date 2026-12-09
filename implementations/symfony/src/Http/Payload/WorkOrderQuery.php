<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;

final class WorkOrderQuery extends PageQuery
{
    #[Text(100, optional: true)]
    public mixed $q = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $projectId = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: WorkOrder::STATES)], optional: true)]
    public mixed $state = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: WorkOrder::PRIORITIES)], optional: true)]
    public mixed $priority = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $ownerId = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $assigneeId = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['true', 'false'])], optional: true)]
    public mixed $overdue = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['true', 'false'])], optional: true)]
    public mixed $includeArchived = Missing::Value;
}
