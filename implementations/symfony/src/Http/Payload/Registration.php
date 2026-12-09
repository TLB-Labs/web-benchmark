<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class Registration
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 120)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $name;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES)]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::EMAIL)]
    public string $email;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 8, max: 64)]
    #[Assert\Length(max: 72, countUnit: Assert\Length::COUNT_BYTES)]
    #[Assert\Regex(pattern: '/\x00/', match: false)]
    public string $password;

    #[Assert\Valid]
    public ?OrganisationSettings $organisation;

    #[Assert\Callback]
    public function rejectNullOrganisation(ExecutionContextInterface $context): void
    {
        if (array_key_exists('organisation', get_object_vars($this)) && $this->organisation === null) {
            InputRules::violation($context, 'invalid_type', 'organisation');
        }
    }
}
