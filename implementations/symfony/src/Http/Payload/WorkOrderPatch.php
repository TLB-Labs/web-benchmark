<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class WorkOrderPatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $title;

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
