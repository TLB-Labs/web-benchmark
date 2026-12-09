<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class TaskInput
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $title;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 1000000)]
    public int $position;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 0, max: 525600)]
    public int $estimatedMinutes;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 0, max: 1000000000)]
    public string $hourlyRateMinor;

    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $description;

    #[Assert\Callback([InputRules::class, 'id'])]
    public ?string $assigneeId;

    #[Assert\Callback([InputRules::class, 'instant'])]
    public ?string $scheduledStart;

    #[Assert\Callback([InputRules::class, 'instant'])]
    public ?string $scheduledEnd;
}
