<?php

namespace App\Http\Requests;

final class Fields
{
    public static function trim(string $value): string
    {
        return trim($value, ' ');
    }

    public static function lowerEmail(string $value): string
    {
        return strtolower(self::trim($value));
    }

    public static function name(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (mb_strlen($value) > 120 || $value === '') {
            return 'out_of_range';
        }

        return preg_match('/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u', $value)
            || ! preg_match('/[^\p{Z}\x{0009}-\x{000D}\x{0085}]/u', $value)
            ? 'invalid_format' : null;
    }

    public static function email(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (strlen($value) > 254) {
            return 'out_of_range';
        }

        $atom = "[a-z0-9!#\$%&'*+/=?^_`{|}~-]+";
        $label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?';

        return preg_match('@\A(?=.{1,64}\\@)'.$atom.'(?:\.'.$atom.')*\\@(?:'.$label.'\.)+'.$label.'\z@D', $value)
            ? null : 'invalid_format';
    }

    public static function password(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (mb_strlen($value) < 8 || mb_strlen($value) > 64 || strlen($value) > 72) {
            return 'out_of_range';
        }

        return str_contains($value, "\0") ? 'invalid_format' : null;
    }

    public static function currency(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return in_array($value, ['EUR', 'GBP', 'JPY', 'KWD', 'USD'], true) ? null : 'invalid_value';
    }

    public static function timeZone(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (strlen($value) > 64) {
            return 'out_of_range';
        }
        if (! preg_match('~\A[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\z~', $value)) {
            return 'invalid_format';
        }

        $zones = file(base_path('contract/time-zones.txt'), FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);

        return in_array($value, $zones, true) ? null : 'invalid_value';
    }

    public static function version(mixed $value): ?string
    {
        if (! is_int($value)) {
            return 'invalid_type';
        }

        return $value >= 1 && $value <= 2147483647 ? null : 'out_of_range';
    }
}
