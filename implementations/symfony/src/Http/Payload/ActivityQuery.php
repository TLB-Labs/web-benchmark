<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ActivityQuery extends PageQuery
{
    private const TYPES = ['organisation', 'membership', 'role', 'customer', 'project',
        'work_order', 'task', 'comment', 'attachment', 'report'];

    #[Field('string', [new Assert\Choice(choices: self::TYPES)], optional: true)]
    public mixed $recordType = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true)]
    public mixed $recordId = Missing::Value;
}
