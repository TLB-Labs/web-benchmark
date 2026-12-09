<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ProjectQuery extends PageQuery
{
    #[Assert\Choice(choices: ['active', 'archived', 'all'])]
    public string $state;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $customerId;
}
