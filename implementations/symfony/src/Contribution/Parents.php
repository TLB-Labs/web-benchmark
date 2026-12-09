<?php

declare(strict_types=1);

namespace App\Contribution;

use App\Entity\Membership;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Payload\AttachmentQuery;
use App\Http\Payload\CommentQuery;
use App\Http\Problem;
use App\Http\RequestMapping;
use App\Work\WorkRepository;
use Doctrine\DBAL\LockMode;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Attribute\MapQueryString;

final readonly class Parents
{
    public const COMMENTS = ['work_order', 'task'];
    public const ATTACHMENTS = ['project', 'work_order', 'task'];

    public function __construct(private WorkRepository $work)
    {
    }

    public function resolve(Membership $actor, string $type, int $id, bool $lock = false): Project|WorkOrder|Task
    {
        $mode = $lock ? LockMode::PESSIMISTIC_READ : LockMode::NONE;

        return match ($type) {
            'project' => $this->work->project($actor, $id, $mode),
            'work_order' => $this->work->workOrder($actor, $id, $mode),
            'task' => $this->work->task($actor, $id, $mode),
        };
    }

    public function listParent(Membership $actor, Request $request, array $types): array
    {
        $argument = $types === self::COMMENTS
            ? static fn (#[MapQueryString(validationFailedStatusCode: 400)] CommentQuery $input) => $input
            : static fn (#[MapQueryString(validationFailedStatusCode: 400)] AttachmentQuery $input) => $input;
        $query = $this->mapping->map($request, $argument, only: ['parentType', 'parentId']);
        $parent = $this->resolve($actor, $query->parentType, (int) $query->parentId);

        return [$parent, $this->mapping->map($request, $argument)->fields()];
    }

    public static function order(Project|WorkOrder|Task $parent): ?WorkOrder
    {
        return match (true) {
            $parent instanceof Task => $parent->workOrder,
            $parent instanceof WorkOrder => $parent,
            default => null,
        };
    }

    public static function requireWritable(Project|WorkOrder|Task $parent): void
    {
        $order = self::order($parent);
        $project = $order?->project ?? $parent;
        if (!$project->active() || in_array($order?->state, ['closed', 'cancelled'], true)) {
            throw new Problem('lifecycle_conflict');
        }
    }

    public static function type(Project|WorkOrder|Task $parent): string
    {
        return match (true) {
            $parent instanceof Project => 'project',
            $parent instanceof WorkOrder => 'work_order',
            $parent instanceof Task => 'task',
        };
    }
}
