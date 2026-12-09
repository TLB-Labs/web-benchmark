<?php

declare(strict_types=1);

namespace App\Contribution;

use App\Entity\Membership;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Http\Parameters;
use App\Http\Problem;
use App\Work\WorkRepository;
use Doctrine\DBAL\LockMode;
use Symfony\Component\HttpFoundation\Request;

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
        $parentFields = [
            'parentType' => static fn (string $value) => in_array($value, $types, true) ? null : 'invalid_value',
            'parentId' => Parameters::idError(...),
        ];
        $values = Parameters::query($request, $parentFields, array_keys($parentFields), only: true);
        $parent = $this->resolve($actor, $values['parentType'], (int) $values['parentId']);

        return [$parent, Parameters::query($request, $parentFields + Parameters::pagination())];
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
