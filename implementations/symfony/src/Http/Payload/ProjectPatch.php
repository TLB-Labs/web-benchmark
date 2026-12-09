<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class ProjectPatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 0, max: 1000000000000)]
    public string $budgetMinor;

    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $description;

    #[Assert\Choice(choices: ['active', 'archived'])]
    public string $state;
}
