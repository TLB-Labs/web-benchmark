<?php

declare(strict_types=1);

namespace App\Http;

use ReflectionClass;
use ReflectionNamedType;
use stdClass;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\PropertyAccess\Exception\InvalidPropertyPathException;
use Symfony\Component\PropertyAccess\PropertyPath;
use Symfony\Component\Validator\ConstraintViolationInterface;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Exception\ValidationFailedException;
use Symfony\Component\Validator\Validator\ValidatorInterface;

final readonly class InputProblems
{
    public function __construct(private ValidatorInterface $validator)
    {
    }

    public function validation(ValidationFailedException $error, Request $request): Problem
    {
        $query = $request->attributes->getBoolean('_query_mapping');
        $fields = [];
        $invalidTypes = [];
        $unknown = false;
        foreach ($error->getViolations() as $violation) {
            $code = self::code($violation);
            $constraint = $violation->getConstraint();
            // Only Serializer errors need to recover the literal JSON member name.
            if (!$query && $code === 'unknown_field' && $constraint === null) {
                $unknown = true;
                continue;
            }
            $path = $violation->getPropertyPath();
            $fields[] = self::field($path, $code, $query);
            if ($constraint === null) {
                $invalidTypes[$path] = true;
            }
        }

        // Symfony stops before validating a partially mapped object. Include
        // violations on fields it could map after type errors or extra attributes.
        if (($invalidTypes !== [] || $unknown) && is_object($error->getValue())) {
            foreach ($this->validator->validate($error->getValue()) as $violation) {
                $path = $violation->getPropertyPath();
                if ($path !== '' && !isset($invalidTypes[$path])) {
                    $fields[] = self::field($path, self::code($violation), $query);
                }
            }
        }

        if ($unknown) {
            $fields = array_merge($fields, iterator_to_array(self::unknownFields(
                json_decode($request->getContent()), new ReflectionClass($request->attributes->getString('_body_mapping')),
            ), false));
        }

        return new Problem($query ? 'invalid_parameters' : 'validation_failed', $fields);
    }

    /** Serializer paths cannot distinguish a literal dot or bracket from a nested segment. */
    private static function unknownFields(stdClass $input, ReflectionClass $dto, string $parent = ''): iterable
    {
        foreach ($input as $name => $value) {
            $pointer = $parent.'/'.self::escape($name);
            if (!$dto->hasProperty($name)) {
                yield Problem::field('body', $pointer, 'unknown_field');
            } elseif ($value instanceof stdClass
                && ($type = $dto->getProperty($name)->getType()) instanceof ReflectionNamedType && !$type->isBuiltin()) {
                yield from self::unknownFields($value, new ReflectionClass($type->getName()), $pointer);
            }
        }
    }

    private static function code(ConstraintViolationInterface $violation): string
    {
        $constraint = $violation->getConstraint();

        return $constraint?->payload ?? match (true) {
            $constraint instanceof Assert\Length, $constraint instanceof Assert\Range, $constraint instanceof Assert\Count => 'out_of_range',
            $constraint instanceof Assert\Choice, $constraint instanceof Assert\IdenticalTo => 'invalid_value',
            $constraint instanceof Assert\Unique => 'duplicate',
            $constraint instanceof Assert\Type => 'invalid_type',
            $constraint instanceof Assert\Callback => $violation->getCode() ?? 'invalid_format',
            $constraint === null => $violation->getMessageTemplate() === 'This attribute was not expected.' ? 'unknown_field' : 'invalid_type',
            default => 'invalid_format',
        };
    }

    private static function field(string $path, string $code, bool $query): array
    {
        if ($query) {
            return Problem::field('query', $path, $code);
        }
        try {
            $parts = $path === '' ? [] : (new PropertyPath($path))->getElements();
        } catch (InvalidPropertyPathException) {
            $parts = [$path];
        }
        $pointer = $parts ? '/'.implode('/', array_map(self::escape(...), $parts)) : '';

        return Problem::field('body', $pointer, $code);
    }

    private static function escape(string $name): string
    {
        return str_replace(['~', '/'], ['~0', '~1'], $name);
    }
}
