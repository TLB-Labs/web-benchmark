<?php

declare(strict_types=1);

namespace App\Http;

use ArrayObject;
use Closure;
use Symfony\Component\HttpFoundation\Request;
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
        self::requireJson($request);

        return self::object(self::decode($request->getContent()));
    }

    public static function readTransition(Request $request, Closure $authorise): ArrayObject
    {
        // Only a recognised action can select a permission. Inspect it before media and field validation.
        try {
            $value = self::decode($request->getContent());
        } catch (Problem $problem) {
            self::requireJson($request);
            throw $problem;
        }

        $action = $value instanceof ArrayObject ? ($value['action'] ?? null) : null;
        if (is_string($action)) {
            $authorise($action);
        }
        self::requireJson($request);

        return self::object($value);
    }

    private static function requireJson(Request $request): void
    {
        if (!preg_match('/\Aapplication\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:"utf-8"|utf-8))?\z/i',
            $request->headers->get('Content-Type', '')
        )) {
            throw new Problem('unsupported_media_type');
        }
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

    private static function object(mixed $value): ArrayObject
    {
        if (!$value instanceof ArrayObject) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_type')]);
        }

        return $value;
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
