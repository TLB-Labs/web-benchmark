<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class CustomerQuery extends PageQuery
{
    #[Assert\Choice(choices: ['active', 'archived', 'all'])]
    public string $state;

    #[Assert\Length(min: 1, max: 100)]
    #[Assert\Regex(InputRules::TEXT)]
    public string $q;
}
