<?php

namespace App\Http\Controllers;

use App\Actions\RequestReport;
use App\Http\Requests\CreateReportRequest;
use App\Http\Requests\Fields;
use App\Http\Resources\ReportResource;
use App\Models\Membership;
use App\Models\Report;
use App\Support\Problem;
use App\Support\QueryParameters;
use App\Support\ReportObjects;
use App\Support\WorkPages;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Gate;
use Symfony\Component\HttpFoundation\StreamedResponse;

final class ReportController
{
    public function index(Request $request): JsonResponse
    {
        $requester = $request->attributes->get(Membership::class);
        Gate::authorize('viewAny', [Report::class, $requester]);
        $parameters = QueryParameters::read($request, WorkPages::pagination() + [
            'state' => fn ($value) => Fields::enum($value, Report::STATES),
        ]);
        $query = Report::query()->forRequester($requester);
        if (isset($parameters['state'])) {
            $query->where('state', $parameters['state']);
        }

        return WorkPages::page(
            $query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"'),
            $parameters,
            ReportResource::collection(...),
        );
    }

    public function store(CreateReportRequest $request, RequestReport $action): JsonResponse
    {
        [$report, $status] = $action(
            $request->user(), $request->attributes->get(Membership::class),
            $request->idempotencyKey(), $request->validated(),
        );

        $response = (new ReportResource($report))->response()->setStatusCode($status)
            ->header('Location', "/organisations/{$report->organisation_id}/reports/{$report->id}");
        // nginx infers a FastCGI redirect from Location when PHP-FPM omits the default status.
        if ($status === 200 && PHP_SAPI === 'fpm-fcgi') {
            $response->header('Status', '200 OK');
        }

        return $response;
    }

    public function show(Request $request): ReportResource
    {
        return new ReportResource($this->visibleReport($request));
    }

    public function download(Request $request, ReportObjects $objects): StreamedResponse
    {
        $report = $this->visibleReport($request);
        if ($report->state !== 'ready') {
            throw new Problem('report_not_ready');
        }

        return $objects->download($report);
    }

    private function visibleReport(Request $request): Report
    {
        $id = QueryParameters::pathId($request, 'reportId');
        $requester = $request->attributes->get(Membership::class);
        $report = Report::query()->forRequester($requester)->findOrFail($id);
        Gate::authorize('view', [$report, $requester]);
        QueryParameters::read($request);

        return $report;
    }
}
