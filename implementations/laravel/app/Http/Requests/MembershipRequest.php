<?php

namespace App\Http\Requests;

use App\Http\Middleware\ResolveDirectoryTarget;
use App\Models\Membership;
use App\Support\Problem;
use App\Support\RecordId;

final class MembershipRequest extends BodyRequest
{
    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);
        $target = $this->attributes->get(ResolveDirectoryTarget::class);

        return $target === null
            ? $this->user()->can('create', [Membership::class, $actor])
            : $this->user()->can('update', [$target, $actor]);
    }

    protected function fields(): array
    {
        if ($this->isMethod('POST')) {
            return [
                'email' => [true, Fields::lowerEmail(...), Fields::email(...)],
                'roleId' => [true, null, RecordId::check(...)],
            ];
        }

        return [
            'version' => [true, null, Fields::version(...)],
            'roleId' => [false, null, RecordId::check(...)],
            'state' => [false, null, self::state(...)],
        ];
    }

    public static function state(mixed $value, bool $allowInvited = false): ?string
    {
        if (! is_string($value)) {
            return 'invalid_type';
        }

        return in_array($value, ['active', 'suspended'], true) || ($allowInvited && $value === 'invited')
            ? null : 'invalid_value';
    }

    protected function passedValidation(): void
    {
        if ($this->isMethod('PATCH') && count($this->validated()) === 1) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }
    }
}
