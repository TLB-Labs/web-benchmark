<?php

namespace App\Http\Requests;

use App\Http\Middleware\ResolveDirectoryTarget;
use App\Models\Membership;
use App\Models\Permission;
use App\Models\Role;
use App\Support\Problem;

final class RoleRequest extends BodyRequest
{
    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);
        $target = $this->attributes->get(ResolveDirectoryTarget::class);

        return $target === null
            ? $this->user()->can('create', [Role::class, $actor])
            : $this->user()->can('update', [$target, $actor]);
    }

    protected function fields(): array
    {
        $create = $this->isMethod('POST');
        $fields = [
            'name' => [$create, Fields::trim(...), self::name(...)],
            'permissions' => [$create, null, fn ($value) => is_array($value) ? null : 'invalid_type'],
        ];

        return $create ? $fields : ['version' => [true, null, Fields::version(...)]] + $fields;
    }

    public function rules(): array
    {
        $rules = parent::rules();
        $permissions = $this->validationData()['permissions'] ?? null;
        if (! is_array($permissions) || $permissions === []) {
            return $rules;
        }

        $catalogue = Permission::pluck('name')->flip();
        $seen = [];
        foreach ($permissions as $index => $permission) {
            $error = match (true) {
                ! is_string($permission) => 'invalid_type',
                ! $catalogue->has($permission) => 'invalid_value',
                isset($seen[$permission]) => 'duplicate',
                default => null,
            };
            if (is_string($permission)) {
                $seen[$permission] = true;
            }
            $rules['permissions.'.$index] = [new WireValue(fn () => $error)];
        }

        return $rules;
    }

    private static function name(mixed $value): ?string
    {
        return is_string($value) && mb_strlen($value) > 80 ? 'out_of_range' : Fields::name($value);
    }

    protected function passedValidation(): void
    {
        if ($this->isMethod('PATCH') && count($this->validated()) === 1) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }
    }
}
