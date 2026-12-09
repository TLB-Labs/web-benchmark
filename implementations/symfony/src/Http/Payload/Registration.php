<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class Registration
{
    #[Text(120)]
    public mixed $name = Missing::Value;

    #[Field('string', [
        new Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES),
        new Assert\NotBlank(payload: 'invalid_format'),
        new Assert\Regex(Wire::EMAIL),
    ])]
    public mixed $email = Missing::Value;

    #[Field('string', [new Assert\Length(min: 8, max: 64), new Assert\Length(max: 72, countUnit: Assert\Length::COUNT_BYTES), new Assert\Regex(pattern: '/\x00/', match: false)])]
    public mixed $password = Missing::Value;

    #[Field(OrganisationSettings::class, optional: true)]
    #[Assert\Valid]
    public OrganisationSettings|Missing|null $organisation = Missing::Value;
}
