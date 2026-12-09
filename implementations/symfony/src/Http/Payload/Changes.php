<?php

declare(strict_types=1);

namespace App\Http\Payload;

abstract class Changes
{
    public function fields(): array
    {
        return array_filter(get_object_vars($this), static fn (mixed $value) => $value !== Missing::Value);
    }
}
