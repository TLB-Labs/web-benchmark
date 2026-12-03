<?php

namespace App\Http\Requests;

use App\Models\Project;

final class ManageProjectRequest extends ManageWorkRecordRequest
{
    protected const MODEL = Project::class;
    protected const PARAMETER = 'projectId';

    protected function fields(): array
    {
        $patch = $this->isMethod('PATCH');
        $fields = [
            'name' => [! $patch, Fields::trim(...), fn ($value) => Fields::text($value, 160)],
            'budgetMinor' => [! $patch, null, Fields::budget(...)],
            'description' => [false, Fields::normaliseLines(...), fn ($value) => $value === null ? null : Fields::text($value, 4000, multiline: true)],
        ];

        return $fields + ($patch ? $this->patchFields() : ['customerId' => [true, null, Fields::id(...)]]);
    }
}
