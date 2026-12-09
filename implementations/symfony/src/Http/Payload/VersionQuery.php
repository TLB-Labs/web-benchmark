<?php

declare(strict_types=1);

namespace App\Http\Payload;

final class VersionQuery
{
    #[Number(1, 2147483647, asString: true)]
    public mixed $version = Missing::Value;
}
