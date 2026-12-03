<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\HttpFoundation\Request;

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

    public static function queryInteger(string $value, int $min, int $max): ?string
    {
        if (!preg_match('/\A(?:0|[1-9][0-9]*)\z/', $value)) {
            return 'invalid_format';
        }

        return $value < $min || $value > $max ? 'out_of_range' : null;
    }

    public static function pagination(): array
    {
        return [
            'offset' => static fn (string $value) => self::queryInteger($value, 0, 2147483647),
            'limit' => static fn (string $value) => self::queryInteger($value, 1, 100),
        ];
    }

    /** @param array<string, callable(string): ?string> $allowed */
    public static function query(Request $request, array $allowed = [], array $required = [], bool $only = false): array
    {
        $raw = $request->server->get('QUERY_STRING', '');
        $values = $errors = [];
        foreach ($raw === '' ? [] : explode('&', $raw) as $part) {
            [$key, $value] = array_pad(explode('=', $part, 2), 2, '');
            if ($only && !isset($allowed[rawurldecode($key)])) {
                continue;
            }
            if (preg_match('/%(?![0-9a-f]{2})/i', $part)) {
                throw new Problem('malformed_request');
            }
            $key = rawurldecode($key);
            $value = urldecode($value);
            if (!mb_check_encoding($key, 'UTF-8') || !mb_check_encoding($value, 'UTF-8')) {
                throw new Problem('malformed_request');
            }

            $code = match (true) {
                array_key_exists($key, $values) => 'duplicate',
                !isset($allowed[$key]) => 'unknown_field',
                default => $allowed[$key]($value),
            };
            $values[$key] = $value;
            if ($code !== null) {
                $errors[] = Problem::field('query', (string) $key, $code);
            }
        }
        foreach ($required as $key) {
            if (!array_key_exists($key, $values)) {
                $errors[] = Problem::field('query', $key, 'required');
            }
        }
        if ($errors !== []) {
            throw new Problem('invalid_parameters', $errors);
        }

        return $values;
    }
}
