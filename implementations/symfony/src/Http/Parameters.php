<?php

declare(strict_types=1);

namespace App\Http;

final class Parameters
{
    public static function pathId(string $value, string $parameter): int
    {
        if (self::idError($value) !== null) {
            throw new Problem('invalid_parameters', [Problem::field('path', $parameter, 'invalid_format')]);
        }

        return (int) $value;
    }

    public static function idError(string $value): ?string
    {
        return preg_match('/\A[1-9][0-9]{0,18}\z/', $value)
            && (strlen($value) < 19 || strcmp($value, (string) PHP_INT_MAX) <= 0)
            ? null : 'invalid_format';
    }
}
