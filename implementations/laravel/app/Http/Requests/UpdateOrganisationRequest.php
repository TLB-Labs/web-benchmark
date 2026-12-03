<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Support\Problem;

final class UpdateOrganisationRequest extends BodyRequest
{
    public function authorize(): bool
    {
        $member = $this->attributes->get(Membership::class);

        return $this->user()->can('update', [$member->organisation, $member]);
    }

    protected function fields(): array
    {
        return [
            'version' => [true, null, Fields::version(...)],
            'name' => [false, Fields::trim(...), Fields::name(...)],
            'timeZone' => [false, null, Fields::timeZone(...)],
        ];
    }

    protected function passedValidation(): void
    {
        $fields = $this->validated();
        if (! array_key_exists('name', $fields) && ! array_key_exists('timeZone', $fields)) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }
    }
}
