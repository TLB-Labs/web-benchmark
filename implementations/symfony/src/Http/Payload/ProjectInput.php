<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ProjectInput
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'id'])]
    public string $customerId;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 0, max: 1000000000000)]
    public string $budgetMinor;

    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $description;
}
