<?php

declare(strict_types=1);

namespace App\Http\Payload;

interface Payload
{
    public static function fields(Fields $fields): array;
}
