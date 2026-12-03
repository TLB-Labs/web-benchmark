<?php

namespace App\Http\Requests;

use Closure;
use Illuminate\Contracts\Validation\ValidationRule;

final class WireValue implements ValidationRule
{
    public bool $implicit = true;

    public function __construct(private readonly Closure $check)
    {
    }

    public function validate(string $attribute, mixed $value, Closure $fail): void
    {
        $code = ($this->check)($value);
        if ($code !== null) {
            $fail($code);
        }
    }
}
