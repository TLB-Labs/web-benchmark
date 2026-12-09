<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ActivityQuery extends PageQuery
{
    private const TYPES = ['organisation', 'membership', 'role', 'customer', 'project',
        'work_order', 'task', 'comment', 'attachment', 'report'];

    #[Assert\Choice(choices: self::TYPES)]
    public string $recordType;

    #[Assert\Callback([InputRules::class, 'id'])]
    public string $recordId;
}
