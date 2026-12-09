<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

class PageQuery
{
    #[Assert\Sequentially([
        new Assert\Length(min: 1, payload: 'invalid_format'),
        new Assert\Regex(InputRules::UNSIGNED),
        new Assert\Range(min: 0, max: 2147483647),
    ])]
    public string $offset;

    #[Assert\Sequentially([
        new Assert\Length(min: 1, payload: 'invalid_format'),
        new Assert\Regex(InputRules::UNSIGNED),
        new Assert\Range(min: 1, max: 100),
    ])]
    public string $limit;
}
