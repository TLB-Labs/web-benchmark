<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;

final class WorkOrderInput
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'id'])]
    public string $projectId;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $title;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'id'])]
    public string $ownerId;

    #[Assert\Choice(choices: WorkOrder::PRIORITIES)]
    public string $priority;

    #[Assert\Sequentially([new Assert\Length(min: 1, payload: 'invalid_format'), new Assert\Date()])]
    public ?string $dueDate;

    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $description;
}
