<?php

namespace App\Support;

use ArrayObject;
use Illuminate\Http\Request;
use JsonException;

/**
 * PHP's JSON decoder discards duplicate member names. After its syntax and UTF-8
 * checks, walk the tokens to reject duplicates and preserve object/array types.
 */
final class JsonBody
{
    private int $offset = 0;

    private function __construct(private readonly string $json)
    {
    }

    public static function read(Request $request): ArrayObject
    {
        if (! preg_match('/\Aapplication\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:"utf-8"|utf-8))?\z/i',
            $request->headers->get('Content-Type', '')
        )) {
            throw new Problem('unsupported_media_type');
        }

        $value = self::decode($request->getContent());
        if (! $value instanceof ArrayObject) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_type')]);
        }

        return $value;
    }

    public static function action(Request $request): ?string
    {
        try {
            $value = self::decode($request->getContent());
        } catch (Problem) {
            return null;
        }
        $action = $value instanceof ArrayObject ? ($value['action'] ?? null) : null;

        return is_string($action) ? $action : null;
    }

    private static function decode(string $raw): mixed
    {
        try {
            json_decode($raw, true, flags: JSON_THROW_ON_ERROR);

            return (new self($raw))->value();
        } catch (JsonException) {
            throw new Problem('malformed_request');
        }
    }

    private function token(): string
    {
        preg_match(
            '~\G[ \t\r\n]*("(?:[^"\\\\]++|\\\\.)*"|[{}\[\]:,]|[^ \t\r\n{}\[\]:,]+)~s',
            $this->json,
            $match,
            offset: $this->offset,
        );
        if (! $match) {
            throw new JsonException('Expected a JSON token');
        }
        $this->offset += strlen($match[0]);

        return $match[1];
    }

    private function value(?string $token = null): mixed
    {
        $token ??= $this->token();
        if ($token === '{') {
            $fields = [];
            $key = $this->token();
            if ($key !== '}') {
                do {
                    $name = json_decode($key, flags: JSON_THROW_ON_ERROR);
                    if (array_key_exists($name, $fields)) {
                        throw new JsonException('Duplicate JSON member');
                    }
                    $this->token(); // Colon.
                    $fields[$name] = $this->value();
                } while ($this->token() === ',' && ($key = $this->token()) !== '}');
            }

            return new ArrayObject($fields);
        }

        if ($token === '[') {
            $items = [];
            $item = $this->token();
            if ($item !== ']') {
                do {
                    $items[] = $this->value($item);
                } while ($this->token() === ',' && ($item = $this->token()) !== ']');
            }

            return $items;
        }

        return json_decode($token, flags: JSON_THROW_ON_ERROR);
    }
}
