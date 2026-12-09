<?php

declare(strict_types=1);

namespace App\Http\Payload;

class PageQuery extends Changes
{
    #[Number(0, 2147483647, asString: true, optional: true)]
    public mixed $offset = Missing::Value;

    #[Number(1, 100, asString: true, optional: true)]
    public mixed $limit = Missing::Value;
}
