<?php

namespace App\Http\Resources;

use App\Models\Project;
use Illuminate\Http\Request;

final class ProjectResource extends ProjectSummaryResource
{
    public function __construct(Project $project, private readonly array $rollups)
    {
        parent::__construct($project);
    }

    public function toArray(Request $request): array
    {
        return parent::toArray($request) + ['description' => $this->description] + $this->rollups;
    }
}
