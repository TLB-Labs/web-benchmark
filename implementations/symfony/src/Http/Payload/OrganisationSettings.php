<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class OrganisationSettings
{
    #[Text(120)]
    public mixed $name = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['EUR', 'GBP', 'JPY', 'KWD', 'USD'])])]
    public mixed $currency = Missing::Value;

    #[Field('string', [
        new Assert\Length(max: 64),
        new Assert\NotBlank(payload: 'invalid_format'),
        new Assert\Regex('~\A[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\z~'),
        new Assert\Choice(callback: [Wire::class, 'timeZones']),
    ])]
    public mixed $timeZone = Missing::Value;
}
