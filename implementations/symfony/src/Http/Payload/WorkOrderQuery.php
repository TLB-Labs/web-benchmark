<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;

final class WorkOrderQuery extends PageQuery
{
    #[Assert\Length(min: 1, max: 100)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $q;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $projectId;

    #[Assert\Choice(choices: WorkOrder::STATES)]
    public string $state;

    #[Assert\Choice(choices: WorkOrder::PRIORITIES)]
    public string $priority;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $ownerId;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $assigneeId;

    #[Assert\Choice(choices: ['true', 'false'])]
    public string $overdue;

    #[Assert\Choice(choices: ['true', 'false'])]
    public string $includeArchived;
}
