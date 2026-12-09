<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\HttpFoundation\Request;

final class JsonRequest
{
    private static function accepts(Request $request): bool
    {
        return (bool) preg_match('/\Aapplication\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:"utf-8"|utf-8))?\z/i',
            $request->headers->get('Content-Type', ''));
    }

    public static function check(Request $request): void
    {
        if (!self::accepts($request)) {
            throw new Problem('unsupported_media_type');
        }
        if ($request->getContentTypeFormat() !== 'json') {
            $request->headers->set('Content-Type', 'application/json');
        }
        $json = $request->getContent();
        if (!str_starts_with(ltrim($json, " \t\r\n"), '{') && json_validate($json)) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_type')]);
        }
    }
}
