<?php

declare(strict_types=1);

namespace App\Controller;

use App\Directory\Activity;
use App\Directory\DirectoryLocks;
use App\Doctrine\Page;
use App\Entity\Membership;
use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Entity\Report;
use App\Entity\User;
use App\Http\ObjectDownload;
use App\Http\Parameters;
use App\Http\Payload\ReportInput;
use App\Http\Payload\ReportQuery;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\Representation;
use App\Http\RequestMapping;
use App\Queue\JobId;
use App\Report\GenerateReport;
use App\Security\OrganisationPermissions;
use App\Storage\Objects;
use App\Work\WorkContext;
use App\Work\WorkMutation;
use App\Work\WorkRepository;
use DateTimeImmutable;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\QueryBuilder;
use League\Flysystem\FilesystemException;
use SortDirection;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\Messenger\MessageBusInterface;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/reports')]
final readonly class ReportController
{
    public function __construct(
        private WorkContext $context,
        private OrganisationPermissions $permissions,
        private EntityManagerInterface $entities,
        private RequestMapping $mapping,
        private WorkRepository $work,
        private Activity $activity,
        private DirectoryLocks $locks,
        private MessageBusInterface $jobs,
        private Objects $objects,
    ) {
    }

    #[Route('', name: 'listReports', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse($this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($request): array {
                $this->permissions->require($actor, PermissionName::SeeReports);
                $parameters = $this->mapping->map($request, static fn (#[MapQueryString(validationFailedStatusCode: 400)] ReportQuery $input) => $input)->fields();
                $query = $this->requestedBy($actor)->addSelect('PUBLIC_ID(report.id) AS HIDDEN publicId')
                    ->orderBy('report.createdAt', SortDirection::Descending)->addOrderBy('publicId', SortDirection::Ascending);
                if (isset($parameters['state'])) {
                    $query->andWhere('report.state = :state')->setParameter('state', $parameters['state']);
                }
                $page = Page::read($query, 'report', $parameters);
                $page['items'] = array_map(self::representation(...), $page['items']);

                return $page;
            }));
    }

    #[Route('', name: 'createReport', methods: ['POST'])]
    public function create(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        $id = Parameters::pathId($organisationId, 'organisationId');
        [$body, $status] = $this->context->write($id, $user->id, function (Membership $actor) use ($request): array {
            $this->permissions->require($actor, PermissionName::SeeReports);
            QueryShape::check($request);
            $key = self::idempotencyKey($request);
            $input = $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] ReportInput $input) => $input)->fields();
            $from = new DateTimeImmutable($input['fromDate'].'T00:00:00Z');
            $to = new DateTimeImmutable($input['toDate'].'T00:00:00Z');
            $project = !isset($input['projectId']) ? null : $this->work->project($actor, (int) $input['projectId']);

            $this->locks->membership($actor->organisationId, $actor->id);
            $report = $this->requestedBy($actor)->andWhere('report.idempotencyKey = :key')->setParameter('key', $key)
                ->getQuery()->getOneOrNullResult();
            if ($report !== null) {
                if ($report->fromDate->format('Y-m-d') !== $from->format('Y-m-d')
                    || $report->toDate->format('Y-m-d') !== $to->format('Y-m-d')
                    || $report->project?->id !== $project?->id) {
                    throw new Problem('idempotency_key_conflict');
                }

                return [self::representation($report), 200];
            }
            $organisation = $this->entities->find(Organisation::class, $actor->organisationId);
            $when = WorkMutation::now();
            $report = new Report($actor, $project, $key, $from, $to, $organisation->timeZone, $when);
            $this->entities->persist($report);
            $this->entities->flush();
            $this->activity->record($actor, 'requested', 'report', $report->id, $when, null, $report->values());
            $this->jobs->dispatch(new GenerateReport(JobId::generate(), $report->id));

            return [self::representation($report), 202];
        });

        $headers = ['Location' => "/organisations/{$id}/reports/{$body['id']}"];
        if ($status === 200 && PHP_SAPI === 'fpm-fcgi') {
            // FastCGI needs an explicit default status alongside Location.
            $headers['Status'] = '200 OK';
        }

        return new JsonResponse($body, $status, $headers);
    }

    #[Route('/{reportId}', name: 'getReport', methods: ['GET'])]
    public function get(string $organisationId, string $reportId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse(self::representation($this->visibleReport($organisationId, $reportId, $request, $user)));
    }

    #[Route('/{reportId}/download', name: 'downloadReport', methods: ['GET'])]
    public function download(string $organisationId, string $reportId, Request $request, #[CurrentUser] User $user): Response
    {
        $report = $this->visibleReport($organisationId, $reportId, $request, $user);
        if ($report->state !== 'ready') {
            throw new Problem('report_not_ready');
        }
        try {
            $stream = $this->objects->read($report->objectKey);
        } catch (FilesystemException) {
            throw new Problem('service_unavailable');
        }

        return new ObjectDownload($stream, 'text/csv; charset=utf-8', "attachment; filename=\"report-{$report->id}.csv\"");
    }

    private function visibleReport(string $organisationId, string $reportId, Request $request, User $user): Report
    {
        return $this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($reportId, $request): Report {
                $id = Parameters::pathId($reportId, 'reportId');
                $report = $this->requestedBy($actor)->andWhere('report.id = :id')->setParameter('id', $id)
                    ->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
                if (!$this->permissions->allows($actor, PermissionName::SeeReports)) {
                    throw new Problem('not_found');
                }
                QueryShape::check($request);

                return $report;
            });
    }

    private function requestedBy(Membership $actor): QueryBuilder
    {
        return $this->entities->createQueryBuilder()->select('report')->from(Report::class, 'report')
            ->where('report.organisationId = :organisation AND report.requester = :requester')
            ->setParameter('organisation', $actor->organisationId)->setParameter('requester', $actor->id);
    }

    private static function representation(Report $report): array
    {
        return Representation::record($report) + $report->values() + [
            'finishedAt' => $report->finishedAt === null ? null : Representation::instant($report->finishedAt),
            'failureCode' => $report->failureCode,
        ];
    }

    private static function idempotencyKey(Request $request): string
    {
        $header = 'Idempotency-Key';
        $value = $request->headers->get($header);
        $code = match (true) {
            $value === null => 'required',
            count($request->headers->all($header)) > 1 || str_contains($value, ',') => 'duplicate',
            !preg_match('/\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/', $value) => 'invalid_format',
            default => null,
        };
        if ($code !== null) {
            throw new Problem('invalid_parameters', [Problem::field('header', $header, $code)]);
        }

        return $value;
    }
}
