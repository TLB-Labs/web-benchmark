<?php

namespace App\Support;

use App\Http\Requests\Fields;
use Illuminate\Http\Request;

final class QueryParameters
{
    public static function read(Request $request, array $allowed = [], bool $onlyAllowed = false): array
    {
        $raw = $request->server->get('QUERY_STRING', '');
        if ($raw === '') {
            return [];
        }

        $values = [];
        $errors = [];
        foreach (explode('&', $raw) as $part) {
            [$key, $value] = array_pad(explode('=', $part, 2), 2, '');
            if ($onlyAllowed && ! array_key_exists(rawurldecode($key), $allowed)) {
                continue;
            }
            if (preg_match('/%(?![0-9a-f]{2})/i', $part)) {
                throw new Problem('malformed_request');
            }
            // The contract applies form-style space decoding to values only.
            $key = rawurldecode($key);
            $value = urldecode($value);
            if (! mb_check_encoding($key, 'UTF-8') || ! mb_check_encoding($value, 'UTF-8')) {
                throw new Problem('malformed_request');
            }

            $code = match (true) {
                array_key_exists($key, $values) => 'duplicate',
                ! array_key_exists($key, $allowed) => 'unknown_field',
                default => $allowed[$key]($value),
            };
            $values[$key] = $value;
            if ($code !== null) {
                $errors[] = Problem::field('query', $key, $code);
            }
        }

        if ($errors) {
            throw new Problem('invalid_parameters', $errors);
        }

        return $values;
    }

    public static function pathId(Request $request, string $parameter): string
    {
        $id = $request->route($parameter);
        if (Fields::id($id) !== null) {
            throw new Problem('invalid_parameters', [Problem::field('path', $parameter, 'invalid_format')]);
        }

        return $id;
    }

    public static function integer(string $value, int $min, int $max): ?string
    {
        if (! preg_match('/\A(?:0|[1-9][0-9]*)\z/', $value)) {
            return 'invalid_format';
        }

        return $value < $min || $value > $max ? 'out_of_range' : null;
    }
}
