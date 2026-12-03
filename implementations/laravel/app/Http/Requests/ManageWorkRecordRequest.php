<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Support\Problem;
use App\Support\QueryParameters;

abstract class ManageWorkRecordRequest extends BodyRequest
{
    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);
        $model = static::MODEL;
        if ($this->isMethod('PATCH')) {
            $id = QueryParameters::pathId($this, static::PARAMETER);
            $model::query()->visibleTo($actor)->findOrFail($id);
        }

        return $this->user()->can('manage', [$model, $actor]);
    }

    protected function patchFields(): array
    {
        return [
            'version' => [true, null, Fields::version(...)],
            'state' => [false, null, Fields::archiveState(...)],
        ];
    }

    protected function passedValidation(): void
    {
        if ($this->isMethod('PATCH')) {
            $input = $this->validated();
            if (count($input) === 1 || (isset($input['state']) && count($input) !== 2)) {
                throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
            }
        }
    }
}
