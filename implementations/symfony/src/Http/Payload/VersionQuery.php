<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class VersionQuery
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 1, max: 2147483647)]
    public string $version;
}
