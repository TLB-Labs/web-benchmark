<?php

namespace App\Http\Requests;

use App\Support\JsonBody;
use App\Support\Problem;
use App\Support\QueryParameters;
use ArrayObject;
use Illuminate\Contracts\Validation\Validator;
use Illuminate\Foundation\Http\FormRequest;

abstract class BodyRequest extends FormRequest
{
    private array $inputFields = [];
    private array $wireErrors = [];

    abstract protected function fields(): array;

    public function rules(): array
    {
        QueryParameters::read($this);
        return $this->checkObject(JsonBody::read($this), $this->fields());
    }

    private function checkObject(ArrayObject $body, array $fields, string $prefix = ''): array
    {
        $rules = [];
        foreach ($fields as $field => $definition) {
            [$required, $normalise, $check] = $definition;
            $children = $definition[3] ?? null;
            $key = $prefix.$field;
            if (! $body->offsetExists($field)) {
                if ($required) {
                    $rules[$key] = ['present'];
                }
                continue;
            }
            $value = $body[$field];
            if ($children !== null && $value instanceof ArrayObject) {
                data_set($this->inputFields, $key, []);
                $rules += $this->checkObject($value, $children, $key.'.');
                continue;
            }
            data_set($this->inputFields, $key, is_string($value) && $normalise ? $normalise($value) : $value);
            $rules[$key] = [new WireValue($check)];
        }

        foreach (array_diff(array_keys($body->getArrayCopy()), array_keys($fields)) as $field) {
            $pointer = self::pointer(rtrim($prefix, '.')).'/'.strtr((string) $field, ['~' => '~0', '/' => '~1']);
            $this->wireErrors[] = Problem::field('body', $pointer, 'unknown_field');
        }

        return $rules;
    }

    public function validationData(): array
    {
        return $this->inputFields;
    }

    public function withValidator(Validator $validator): void
    {
        $validator->after(function (Validator $validator): void {
            if ($this->wireErrors) {
                $validator->errors()->add('__wire', 'unknown_field');
            }
        });
    }

    protected function failedValidation(Validator $validator): never
    {
        $errors = $this->wireErrors;
        foreach ($validator->errors()->messages() as $field => $codes) {
            if ($field === '__wire') {
                continue;
            }
            foreach ($codes as $code) {
                $errors[] = Problem::field('body', self::pointer($field), $code);
            }
        }

        throw new Problem('validation_failed', $errors);
    }

    public function messages(): array
    {
        return ['present' => 'required'];
    }

    private static function pointer(string $field): string
    {
        return $field === '' ? '' : '/'.str_replace('.', '/', $field);
    }
}
