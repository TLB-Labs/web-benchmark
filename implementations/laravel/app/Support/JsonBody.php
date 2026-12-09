<?php

namespace App\Support;

use Illuminate\Http\Request;
use JsonException;
use stdClass;

final class JsonBody
{
    public static function read(Request $request): stdClass
    {
        if (! preg_match('/\Aapplication\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:"utf-8"|utf-8))?\z/i',
            $request->headers->get('Content-Type', '')
        )) {
            throw new Problem('unsupported_media_type');
        }

        try {
            $value = json_decode($request->getContent(), flags: JSON_THROW_ON_ERROR);
        } catch (JsonException) {
            throw new Problem('malformed_request');
        }
        if (! $value instanceof stdClass) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_type')]);
        }

        return $value;
    }

    public static function action(Request $request): ?string
    {
        $action = $request->json('action');

        return is_string($action) ? $action : null;
    }
}
