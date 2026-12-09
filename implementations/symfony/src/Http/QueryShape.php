<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\EventDispatcher\Attribute\AsEventListener;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\HttpKernel\Event\ControllerArgumentsEvent;

final class QueryShape
{
    // Mark input errors until the stock mapper at -10100 has resolved the DTOs.
    #[AsEventListener(priority: -10099)]
    public function onArguments(ControllerArgumentsEvent $event): void
    {
        $request = $event->getRequest();
        if (str_starts_with($request->getPathInfo(), '/_bench/')) {
            return;
        }
        $request->attributes->set('_mapping_input', true);
        $raw = $request->server->getString('QUERY_STRING');
        $allowed = [];
        foreach ($event->getArguments() as $argument) {
            if ($argument instanceof MapQueryString) {
                $request->attributes->set('_query_mapping', true);
                if ($raw !== '') {
                    $allowed = array_fill_keys(array_map(
                        static fn (\ReflectionProperty $property) => $property->getName(),
                        (new \ReflectionClass($argument->metadata->getType()))->getProperties(\ReflectionProperty::IS_PUBLIC),
                    ), true);
                }
            }
            if ($argument instanceof MapRequestPayload) {
                $request->attributes->set('_body_mapping', $argument->metadata->getType());
                JsonRequest::check($request);
            }
        }

        self::check($raw, $allowed);
    }

    #[AsEventListener(priority: -10101)]
    public function finishMapping(ControllerArgumentsEvent $event): void
    {
        $event->getRequest()->attributes->remove('_mapping_input');
    }

    public static function check(string $raw, array $allowed, bool $only = false): void
    {
        if ($raw === '') {
            return;
        }

        $seen = $errors = [];
        foreach (explode('&', $raw) as $part) {
            $key = rawurldecode(explode('=', $part, 2)[0]);
            if ($only && !isset($allowed[$key])) {
                continue;
            }
            if (preg_match('/%(?![0-9a-f]{2})/i', $part) || !mb_check_encoding(rawurldecode($part), 'UTF-8')) {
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
