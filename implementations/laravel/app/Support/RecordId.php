<?php

namespace App\Support;

final class RecordId
{
    public static function check(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return preg_match('/\A[1-9][0-9]{0,18}\z/', $value)
            && (strlen($value) < 19 || strcmp($value, '9223372036854775807') <= 0)
            ? null : 'invalid_format';
    }

    public static function fromPath(string $value, string $parameter): string
    {
        if (self::check($value) !== null) {
            throw new Problem('invalid_parameters', [Problem::field('path', $parameter, 'invalid_format')]);
        }

        return $value;
    }
}
