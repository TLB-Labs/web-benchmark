<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\HttpFoundation\Request;

final class QueryShape
{
    /** Symfony reads values from the query bag. Check wire details PHP discards before it gets there. */
    public static function check(Request $request, array $allowed = [], bool $only = false): void
    {
        $raw = $request->server->get('QUERY_STRING', '');
        if ($raw === '') {
            return;
        }

        $seen = $errors = [];
        foreach (explode('&', $raw) as $part) {
            $key = urldecode(explode('=', $part, 2)[0]);
            if ($only && !isset($allowed[$key])) {
                continue;
            }
            if (preg_match('/%(?![0-9a-f]{2})/i', $part) || !mb_check_encoding(urldecode($part), 'UTF-8')) {
                throw new Problem('malformed_request');
            }
            if (isset($seen[$key]) || !isset($allowed[$key])) {
                $errors[] = Problem::field('query', $key, isset($seen[$key]) ? 'duplicate' : 'unknown_field');
            }
            $seen[$key] = true;
        }
        if ($errors !== []) {
            throw new Problem('invalid_parameters', $errors);
        }
    }
}
