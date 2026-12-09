<?php

declare(strict_types=1);

namespace App\Controller;

use App\Doctrine\Page;
use App\Entity\Membership;
use App\Entity\Notification;
use App\Entity\User;
use App\Http\Parameters;
use App\Http\Payload\NotificationQuery;
use App\Http\Payload\NotificationRead;
use App\Http\Problem;
use App\Http\QueryShape;
use App\Http\Representation;
use App\Http\RequestMapping;
use App\Work\WorkContext;
use App\Work\WorkMutation;
use Doctrine\DBAL\ArrayParameterType;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\ParameterType;
use Doctrine\ORM\EntityManagerInterface;
use Doctrine\ORM\QueryBuilder;
use SortDirection;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;
use Symfony\Component\HttpKernel\Attribute\MapRequestPayload;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;

#[Route('/organisations/{organisationId}/notifications')]
final readonly class NotificationController
{
    public function __construct(
        private WorkContext $context,
        private RequestMapping $mapping,
        private EntityManagerInterface $entities,
        private Connection $database,
    ) {
    }

    #[Route('', name: 'listNotifications', methods: ['GET'])]
    public function list(string $organisationId, Request $request, #[CurrentUser] User $user): JsonResponse
    {
        return new JsonResponse($this->context->read(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($request): array {
                $parameters = $this->mapping->map($request, static fn (#[MapQueryString(validationFailedStatusCode: 400)] NotificationQuery $input) => $input)->fields();
                $query = $this->recipient($actor)->addSelect('actorMember', 'person', 'PUBLIC_ID(notification.id) AS HIDDEN publicId')
                    ->leftJoin('notification.actor', 'actorMember')->leftJoin('actorMember.user', 'person')
                    ->orderBy('notification.createdAt', SortDirection::Descending)->addOrderBy('publicId', SortDirection::Ascending);
                if (isset($parameters['read'])) {
                    $query->andWhere($parameters['read'] === 'true' ? 'notification.readAt IS NOT NULL' : 'notification.readAt IS NULL');
                }
                $page = Page::read($query, 'notification', $parameters);
                $events = $this->events($actor, $page['items']);
                $page['items'] = array_map(static fn (Notification $item) => Representation::record($item) + [
                    'actor' => $item->actor === null ? ['type' => 'worker'] : Representation::memberReference($item->actor),
                    'occurredAt' => Representation::instant($item->eventAt),
                    'readAt' => $item->readAt === null ? null : Representation::instant($item->readAt),
                    'events' => $events[$item->id],
                ], $page['items']);

                return $page;
            }));
    }

    #[Route('/{notificationId}', name: 'markNotificationRead', methods: ['PATCH'])]
    public function mark(string $organisationId, string $notificationId, Request $request, #[CurrentUser] User $user): Response
    {
        $this->context->write(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($notificationId, $request): void {
                $id = Parameters::pathId($notificationId, 'notificationId');
                $this->recipient($actor)->select('notification.id')->andWhere('notification.id = :id')->setParameter('id', $id)
                    ->getQuery()->getOneOrNullResult() ?? throw new Problem('not_found');
                $this->validate($request);
                $this->markUnread($actor)->andWhere('notification.id = :id')->setParameter('id', $id)->getQuery()->execute();
            }, lockGrants: false);

        return new Response(status: 204);
    }

    #[Route('', name: 'markAllNotificationsRead', methods: ['PATCH'])]
    public function markAll(string $organisationId, Request $request, #[CurrentUser] User $user): Response
    {
        $this->context->write(Parameters::pathId($organisationId, 'organisationId'), $user->id,
            function (Membership $actor) use ($request): void {
                $this->validate($request);
                $this->markUnread($actor)->getQuery()->execute();
            }, lockGrants: false);

        return new Response(status: 204);
    }

    private function markUnread(Membership $actor): QueryBuilder
    {
        return $this->entities->createQueryBuilder()->update(Notification::class, 'notification')
            ->set('notification.readAt', ':when')->set('notification.updatedAt', ':when')
            ->where('notification.organisationId = :organisation AND notification.recipient = :recipient AND notification.readAt IS NULL')
            ->setParameter('when', WorkMutation::now(), 'precise_timestamp')
            ->setParameter('organisation', $actor->organisationId)->setParameter('recipient', $actor->id);
    }

    private function validate(Request $request): void
    {
        QueryShape::check($request);
        $this->mapping->map($request, static fn (#[MapRequestPayload(acceptFormat: 'json')] NotificationRead $input) => $input);
    }

    private function recipient(Membership $actor): QueryBuilder
    {
        return $this->entities->createQueryBuilder()->select('notification')->from(Notification::class, 'notification')
            ->where('notification.organisationId = :organisation AND notification.recipient = :recipient')
            ->setParameter('organisation', $actor->organisationId)->setParameter('recipient', $actor->id);
    }

    private function events(Membership $actor, array $notifications): array
    {
        if ($notifications === []) {
            return [];
        }
        $rows = $this->database->fetchAllAssociative(
            'SELECT * FROM notification_events WHERE organisation_id = ? AND notification_id IN (?) ORDER BY notification_id, position',
            [$actor->organisationId, array_map(static fn (Notification $item) => $item->id, $notifications)],
            [ParameterType::INTEGER, ArrayParameterType::INTEGER],
        );
        $events = [];
        foreach ($rows as $row) {
            $events[$row['notification_id']][] = [
                'type' => $row['event'], 'record' => ['type' => $row['record_type'], 'id' => (string) $row['record_id']],
                'workOrderNumber' => $row['work_order_number'] === null ? null : (int) $row['work_order_number'],
                'workOrderTitle' => $row['work_order_title'], 'taskTitle' => $row['task_title'],
            ];
        }

        return $events;
    }
}
