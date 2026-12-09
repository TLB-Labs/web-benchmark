<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

class PageQuery
{
    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 0, max: 2147483647)]
    public string $offset;

    #[Assert\Length(min: 1, payload: 'invalid_format')]
    #[Assert\Regex(InputRules::UNSIGNED)]
    #[Assert\Range(min: 1, max: 100)]
    public string $limit;
}
