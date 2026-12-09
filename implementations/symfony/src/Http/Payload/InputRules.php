<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Http\Parameters;
use DateTimeImmutable;
use DateTimeZone;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class InputRules
{
    public const EMAIL = <<<'PATTERN'
    @\A(?=.{1,64}\@)[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*\@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\z@
    PATTERN;

    public const TEXT = '/\A(?=.*[^\p{Z}\x{0009}-\x{000D}\x{0085}])[^\x{0000}-\x{001F}\x{007F}-\x{009F}]*\z/us';
    public const MULTILINE = '/\A(?=.*[^\p{Z}\x{0009}-\x{000D}\x{0085}])[^\x{0000}-\x{0008}\x{000B}-\x{001F}\x{007F}-\x{009F}]*\z/us';
    public const UNSIGNED = '/\A(?:0|[1-9][0-9]*)\z/';

    public const NORMALISE = [
        'email' => [self::class, 'email'],
        'name' => [self::class, 'trimSpaces'],
        'title' => [self::class, 'trimSpaces'],
        'contactName' => [self::class, 'trimSpaces'],
        'q' => [self::class, 'trimSpaces'],
        'description' => [self::class, 'lineEndings'],
        'postalAddress' => [self::class, 'lineEndings'],
        'notes' => [self::class, 'lineEndings'],
        'reason' => [self::class, 'lineEndings'],
        'body' => [self::class, 'lineEndings'],
    ];

    public static function trimSpaces(mixed $value): mixed
    {
        return is_string($value) ? trim($value, ' ') : $value;
    }

    public static function email(mixed $value): mixed
    {
        return is_string($value) ? strtolower(trim($value, ' ')) : $value;
    }

    public static function lineEndings(mixed $value): mixed
    {
        return is_string($value) ? str_replace(["\r\n", "\r"], "\n", $value) : $value;
    }

    public static function id(?string $value, ExecutionContextInterface $context): void
    {
        if ($value !== null && ($code = Parameters::idError($value)) !== null) {
            self::violation($context, $code);
        }
    }

    public static function date(?string $value, ExecutionContextInterface $context): void
    {
        if ($value !== null && !self::validDate($value)) {
            self::violation($context, 'invalid_format');
        }
    }

    public static function validDate(string $value): bool
    {
        return preg_match('/\A([0-9]{4})-([0-9]{2})-([0-9]{2})\z/', $value, $parts)
            && checkdate((int) $parts[2], (int) $parts[3], (int) $parts[1]);
    }

    public static function instant(?string $value, ExecutionContextInterface $context): void
    {
        if ($value === null) {
            return;
        }
        if (!preg_match('/\A([0-9]{4}-[0-9]{2}-[0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\z/', $value, $parts)
            || !self::validDate($parts[1]) || str_ends_with($value, '-00:00')) {
            self::violation($context, 'invalid_format');

            return;
        }
        $year = (int) (new DateTimeImmutable($value))->setTimezone(new DateTimeZone('UTC'))->format('Y');
        if ($year < 1 || $year > 9999) {
            self::violation($context, 'out_of_range');
        }
    }

    public static function timeZones(): array
    {
        return file(dirname(__DIR__, 3).'/contract/time-zones.txt', FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);
    }

    public static function patch(object $input, ExecutionContextInterface $context): void
    {
        if (isset($input->version) && count(get_object_vars($input)) === 1) {
            self::violation($context, 'invalid_combination');
        }
    }

    public static function violation(ExecutionContextInterface $context, string $code, string $path = ''): void
    {
        $context->buildViolation($code)->atPath($path)->setCode($code)->addViolation();
    }
}
