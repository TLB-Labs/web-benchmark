<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class OrganisationSettings
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 120)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Choice(choices: ['EUR', 'GBP', 'JPY', 'KWD', 'USD'])]
    public string $currency;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(max: 64)]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex('~\A[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\z~')]
    #[Assert\Choice(callback: [InputRules::class, 'timeZones'])]
    public string $timeZone;
}
