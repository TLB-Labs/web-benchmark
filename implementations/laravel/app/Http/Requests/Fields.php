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
        return self::text($value, 120);
    }

    public static function normaliseLines(string $value): string
    {
        return str_replace(["\r\n", "\r"], "\n", $value);
    }

    public static function text(mixed $value, int $max, bool $multiline = false): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (mb_strlen($value) > $max || $value === '') {
            return 'out_of_range';
        }

        $controls = $multiline
            ? '/[\x{0000}-\x{0008}\x{000B}-\x{001F}\x{007F}-\x{009F}]/u'
            : '/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u';

        return preg_match($controls, $value) || ! preg_match('/[^\p{Z}\x{0009}-\x{000D}\x{0085}]/u', $value)
            ? 'invalid_format' : null;
    }

    public static function phone(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return preg_match('/\A\+[1-9][0-9]{1,14}\z/', $value) ? null : 'invalid_format';
    }

    public static function id(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return preg_match('/\A[1-9][0-9]{0,18}\z/', $value)
            && (strlen($value) < 19 || strcmp($value, '9223372036854775807') <= 0)
            ? null : 'invalid_format';
    }

    public static function budget(mixed $value): ?string
    {
        return self::minorAmount($value, 1000000000000);
    }

    public static function minorAmount(mixed $value, int $max): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (! preg_match('/\A(?:0|[1-9][0-9]*)\z/', $value)) {
            return 'invalid_format';
        }

        return $value <= $max ? null : 'out_of_range';
    }

    public static function archiveState(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return in_array($value, ['active', 'archived'], true) ? null : 'invalid_value';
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
        return self::integer($value, 1, 2147483647);
    }

    public static function integer(mixed $value, int $min, int $max): ?string
    {
        if (! is_int($value)) {
            return 'invalid_type';
        }

        return $value >= $min && $value <= $max ? null : 'out_of_range';
    }

    public static function enum(mixed $value, array $choices): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return in_array($value, $choices, true) ? null : 'invalid_value';
    }

    public static function date(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (! preg_match('/\A([0-9]{4})-([0-9]{2})-([0-9]{2})\z/', $value, $parts)
            || ! checkdate((int) $parts[2], (int) $parts[3], (int) $parts[1])) {
            return 'invalid_format';
        }

        return null;
    }

    public static function inputInstant(mixed $value): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }
        if (! preg_match('/\A([0-9]{4}-[0-9]{2}-[0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\z/', $value, $parts)
            || self::date($parts[1]) !== null || str_ends_with($value, '-00:00')) {
            return 'invalid_format';
        }

        $year = (int) (new \DateTimeImmutable($value))->setTimezone(new \DateTimeZone('UTC'))->format('Y');

        return $year >= 1 && $year <= 9999 ? null : 'out_of_range';
    }
}
