<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class OrganisationPatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Length(min: 1, max: 120)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\Length(max: 64)]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex('~\A[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\z~')]
    #[Assert\Choice(callback: [InputRules::class, 'timeZones'])]
    public string $timeZone;
}
