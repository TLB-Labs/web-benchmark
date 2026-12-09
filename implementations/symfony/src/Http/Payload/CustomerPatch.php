<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

#[Assert\Callback([InputRules::class, 'patch'])]
final class CustomerPatch
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\Length(min: 1, max: 160)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\Length(min: 1, max: 120)]
    #[Assert\Regex(InputRules::TEXT)]
    public ?string $contactName;

    #[Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES)]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::EMAIL)]
    public ?string $email;

    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex('/\A\+[1-9][0-9]{1,14}\z/')]
    public ?string $phone;

    #[Assert\Length(min: 1, max: 500)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $postalAddress;

    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public ?string $notes;

    #[Assert\Choice(choices: ['active', 'archived'])]
    public string $state;
}
