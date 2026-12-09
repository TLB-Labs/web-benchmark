<?php

declare(strict_types=1);

namespace App\Http;

use App\Http\Payload\Field;
use Closure;
use stdClass;
use Symfony\Component\DependencyInjection\Attribute\Autowire;
use Symfony\Component\HttpFoundation\Exception\JsonException;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Controller\ArgumentResolver\RequestPayloadValueResolver;
use Symfony\Component\HttpKernel\ControllerMetadata\ArgumentMetadataFactory;
use Symfony\Component\HttpKernel\Event\ControllerArgumentsEvent;
use Symfony\Component\HttpKernel\Exception\HttpExceptionInterface;
use Symfony\Component\HttpKernel\HttpKernelInterface;
use Symfony\Component\PropertyAccess\PropertyPath;
use Symfony\Component\Serializer\Exception\ExtraAttributesException;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Exception\ValidationFailedException;

final readonly class RequestMapping
{
    public function __construct(
        #[Autowire(service: 'argument_resolver.request_payload')]
        private RequestPayloadValueResolver $resolver,
        private HttpKernelInterface $kernel,
        private ArgumentMetadataFactory $metadata = new ArgumentMetadataFactory(),
    ) {
    }

    /**
     * Map the typed argument at the command's validation boundary. The
     * controller has already established the required target visibility.
     *
     * @template T of object
     * @param Closure(T): T $argument
     * @return T
     */
    public function map(Request $request, Closure $argument, ?array $only = null, ?Closure $authoriseAction = null): object
    {
        [$metadata] = $this->metadata->createArgumentMetadata($argument);
        [$mapping] = $this->resolver->resolve($request, $metadata);
        $query = $mapping instanceof MapQueryString;
        if ($query) {
            $allowed = array_fill_keys($only ?? array_keys(get_class_vars($metadata->getType())), true);
            QueryShape::check($request, $allowed, $only !== null);
            if ($only !== null) {
                $request = $request->duplicate(query: array_intersect_key($request->query->all(), $allowed));
            }
        } else {
            if (!self::isJson($request)) {
                if ($authoriseAction !== null && ($action = self::transitionAction($request)) !== null) {
                    $authoriseAction($action);
                }
                throw new Problem('unsupported_media_type');
            }
            if ($request->getContentTypeFormat() !== 'json') {
                $request = $request->duplicate();
                $request->headers->set('Content-Type', 'application/json');
            }
            $body = $request->getContent();
            if (!str_starts_with(ltrim($body, " \t\r\n"), '{') && json_validate($body)) {
                throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_type')]);
            }
        }

        $event = new ControllerArgumentsEvent($this->kernel, $argument, [$mapping], $request, HttpKernelInterface::MAIN_REQUEST);
        try {
            $this->resolver->onKernelControllerArguments($event);
        } catch (ExtraAttributesException $error) {
            $source = $query ? null : json_decode($request->getContent());
            $fields = array_map(static function (string $path) use ($source, $query): array {
                if ($query) {
                    return Problem::field('query', $path, 'unknown_field');
                }
                // Serializer paths flatten literal dots and brackets in unknown names.
                $parts = $source instanceof stdClass ? self::findPath($source, $path) : null;

                return self::bodyField($parts ?? [$path], 'unknown_field');
            }, $error->getExtraAttributes());
            throw new Problem($query ? 'invalid_parameters' : 'validation_failed', $fields);
        } catch (HttpExceptionInterface $error) {
            $failure = $error->getPrevious();
            if ($failure instanceof ValidationFailedException) {
                throw new Problem($query ? 'invalid_parameters' : 'validation_failed', self::fields($failure, $query));
            }

            throw new Problem(match ($error->getStatusCode()) {
                415 => 'unsupported_media_type',
                400 => 'malformed_request',
                default => 'validation_failed',
            });
        }

        return $event->getArguments()[0];
    }

    private static function isJson(Request $request): bool
    {
        return (bool) preg_match('/\Aapplication\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:"utf-8"|utf-8))?\z/i',
            $request->headers->get('Content-Type', ''));
    }

    private static function transitionAction(Request $request): ?string
    {
        try {
            $action = $request->toArray()['action'] ?? null;

            return is_string($action) ? $action : null;
        } catch (JsonException) {
            return null;
        }
    }

    private static function fields(ValidationFailedException $failure, bool $query): array
    {
        $fields = [];
        foreach ($failure->getViolations() as $violation) {
            $constraint = $violation->getConstraint();
            $code = $constraint?->payload ?? match ($constraint ? $constraint::class : null) {
                Assert\Length::class, Assert\Range::class, Assert\Count::class => 'out_of_range',
                Assert\Choice::class, Assert\IdenticalTo::class => 'invalid_value',
                Assert\Unique::class => 'duplicate',
                Assert\Type::class => 'invalid_type',
                null => $violation->getMessageTemplate() === 'This attribute was not expected.' ? 'unknown_field' : 'invalid_type',
                default => $constraint instanceof Field || $constraint instanceof Assert\Callback
                    ? $violation->getCode() : 'invalid_format',
            };
            $fields[] = self::field($violation->getPropertyPath(), $code ?? 'invalid_format', $query);
        }

        return $fields;
    }

    private static function field(string $path, string $code, bool $query): array
    {
        if ($query) {
            return Problem::field('query', $path, $code);
        }
        $parts = $path === '' ? [] : (new PropertyPath($path))->getElements();

        return self::bodyField($parts, $code);
    }

    private static function bodyField(array $parts, string $code): array
    {
        $pointer = $parts ? '/'.implode('/', array_map(
            static fn (string $part) => str_replace(['~', '/'], ['~0', '~1'], $part), $parts,
        )) : '';

        return Problem::field('body', $pointer, $code);
    }

    private static function findPath(stdClass $data, string $path, string $prefix = ''): ?array
    {
        foreach ($data as $name => $value) {
            $qualified = PropertyPath::append($prefix, $name);
            if ($value instanceof stdClass && str_starts_with($path, $qualified)
                && ($nested = self::findPath($value, $path, $qualified)) !== null) {
                return [$name, ...$nested];
            }
            if ($qualified === $path) {
                return [$name];
            }
        }

        return null;
    }
}
