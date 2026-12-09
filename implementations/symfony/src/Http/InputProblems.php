<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\PropertyAccess\Exception\InvalidPropertyPathException;
use Symfony\Component\PropertyAccess\PropertyPath;
use Symfony\Component\Serializer\Exception\ExtraAttributesException;
use Symfony\Component\Validator\ConstraintViolationInterface;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Exception\ValidationFailedException;
use Symfony\Component\Validator\Validator\ValidatorInterface;

final readonly class InputProblems
{
    public function __construct(private ValidatorInterface $validator)
    {
    }

    public function validation(ValidationFailedException $error, bool $query): Problem
    {
        $fields = [];
        $invalidTypes = [];
        foreach ($error->getViolations() as $violation) {
            $code = self::code($violation);
            $path = $violation->getPropertyPath();
            $fields[] = self::field($path, $code, $query);
            if ($violation->getConstraint() === null) {
                $invalidTypes[$path] = true;
            }
        }

        // Symfony stops before validating a partially mapped object. Include
        // violations on fields it could map without repeating the type errors.
        if ($invalidTypes !== [] && is_object($error->getValue())) {
            foreach ($this->validator->validate($error->getValue()) as $violation) {
                $path = $violation->getPropertyPath();
                if ($path !== '' && !isset($invalidTypes[$path])) {
                    $fields[] = self::field($path, self::code($violation), $query);
                }
            }
        }

        return new Problem($query ? 'invalid_parameters' : 'validation_failed', $fields);
    }

    public static function unknown(ExtraAttributesException $error): Problem
    {
        return new Problem('validation_failed', array_map(
            static fn (string $path) => self::field($path, 'unknown_field', false), $error->getExtraAttributes(),
        ));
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
        $pointer = $parts ? '/'.implode('/', array_map(
            static fn (string $part) => str_replace(['~', '/'], ['~0', '~1'], $part), $parts,
        )) : '';

        return Problem::field('body', $pointer, $code);
    }
}
