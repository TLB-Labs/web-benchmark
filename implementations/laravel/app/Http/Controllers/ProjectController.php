<?php

namespace App\Http\Controllers;

use App\Actions\ManageWorkRecords;
use App\Http\Requests\Fields;
use App\Http\Requests\ManageProjectRequest;
use App\Http\Resources\ProjectResource;
use App\Http\Resources\ProjectSummaryResource;
use App\Http\Responses\InvisibleCreateResponse;
use App\Models\Membership;
use App\Models\Project;
use App\Support\ProjectRollups;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;

final class ProjectController
{
    public function index(Request $request): JsonResponse
    {
        $parameters = WorkPages::parameters($request, ['customerId' => Fields::id(...)]);
        $query = Project::query()->visibleTo($request->attributes->get(Membership::class))
            ->select('id', 'customer_id', 'name', 'state', 'budget_minor', 'version', 'created_at', 'updated_at')
            ->with('customer:id,name');
        if (isset($parameters['customerId'])) {
            $query->where('customer_id', $parameters['customerId']);
        }

        return WorkPages::response($query, $parameters, ProjectSummaryResource::class);
    }

    public function show(Request $request): ProjectResource
    {
        $id = QueryParameters::pathId($request, 'projectId');
        $actor = $request->attributes->get(Membership::class);
        $project = Project::query()->visibleTo($actor)->with('customer:id,name')->findOrFail($id);
        QueryParameters::read($request);

        return new ProjectResource($project, ProjectRollups::detail($project, $actor));
    }

    public function store(ManageProjectRequest $request, ManageWorkRecords $action): JsonResponse|Response
    {
        $actor = $request->attributes->get(Membership::class);
        $result = $action->createProject($request->user(), $actor, $request->validated());
        if ($result === null) {
            return new InvisibleCreateResponse;
        }
        [$project, $rollups] = $result;

        return (new ProjectResource($project, $rollups))->response()->setStatusCode(201)
            ->header('Location', "/organisations/{$actor->organisation_id}/projects/{$project->id}");
    }

    public function update(ManageProjectRequest $request, ManageWorkRecords $action): ProjectResource
    {
        return new ProjectResource(...$action->updateProject(
            $request->user(), $request->attributes->get(Membership::class),
            $request->route('projectId'), $request->validated(),
        ));
    }
}
