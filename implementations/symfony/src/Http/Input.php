<?php

declare(strict_types=1);

namespace App\Http;

use App\Http\Payload\CommentInput;
use App\Http\Payload\Fields;
use App\Http\Payload\OrganisationSettings;
use App\Http\Payload\Payload;
use App\Http\Payload\Registration;
use ArrayObject;
use Closure;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Validator\ValidatorInterface;

final readonly class Input
{
    public function __construct(private ValidatorInterface $validator, private string $timeZoneInventory)
    {
    }

    /**
     * @template T of Payload
     * @param class-string<T> $type
     * @return T
     */
    public function read(Request $request, string $type, ?Closure $schema = null): Payload
    {
        return $this->validate(JsonBody::read($request), $type, $request->isMethod('PATCH'), $schema);
    }

    /**
     * @template T of Payload
     * @param class-string<T> $type
     * @return T
     */
    public function validate(ArrayObject $data, string $type, bool $patch = false, ?Closure $schema = null): Payload
    {
        $fields = new Fields($this->timeZoneInventory);
        $schema = ($schema ?? $type::fields(...))($fields);
        $errors = [];
        $this->normalise($data, $schema, '', $errors);
        if ($type === Registration::class && ($data['organisation'] ?? null) instanceof ArrayObject) {
            $this->normalise($data['organisation'], OrganisationSettings::fields($fields), '/organisation', $errors);
        }
        if ($type === CommentInput::class && ($data['parent'] ?? null) instanceof ArrayObject) {
            $this->normalise($data['parent'], CommentInput::parentFields(), '/parent', $errors);
        }

        foreach ($this->validator->validate($data, new Assert\Collection(fields: $schema)) as $violation) {
            preg_match_all('/\[([^\]]*)\]/', $violation->getPropertyPath(), $segments);
            $pointer = $segments[1] === [] ? '' : '/'.implode('/', $segments[1]);
            $code = match ($violation->getCode()) {
                Assert\Collection::MISSING_FIELD_ERROR => 'required',
                Assert\Count::TOO_FEW_ERROR => 'out_of_range',
                Assert\NotNull::IS_NULL_ERROR, Assert\Type::INVALID_TYPE_ERROR => 'invalid_type',
                default => $violation->getCode(),
            };
            $errors[] = Problem::field('body', $pointer, $code);
        }
        if ($errors === [] && $patch && count($data) === 1 && isset($data['version'])) {
            $errors[] = Problem::field('body', '', 'invalid_combination');
        }
        if ($errors !== []) {
            throw new Problem('validation_failed', $errors);
        }

        if ($type === Registration::class && isset($data['organisation'])) {
            $data['organisation'] = new OrganisationSettings(...$data['organisation']->getArrayCopy());
        }

        return new $type(...$data->getArrayCopy());
    }

    private function normalise(ArrayObject $data, array $schema, string $path, array &$errors): void
    {
        foreach ($data as $key => $value) {
            if (!array_key_exists($key, $schema)) {
                $pointer = $path.'/'.str_replace(['~', '/'], ['~0', '~1'], (string) $key);
                $errors[] = Problem::field('body', $pointer, 'unknown_field');
                $data->offsetUnset($key);
            } elseif (is_string($value)) {
                $data[$key] = match ($key) {
                    'email' => strtolower(trim($value, ' ')),
                    'name', 'title', 'contactName' => trim($value, ' '),
                    'description', 'postalAddress', 'notes', 'reason', 'body' => str_replace(["\r\n", "\r"], "\n", $value),
                    default => $value,
                };
            }
        }
    }
}
