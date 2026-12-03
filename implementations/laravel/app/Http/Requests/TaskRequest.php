<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Models\Task;
use App\Models\WorkOrder;
use App\Support\JsonBody;
use App\Support\Problem;
use Carbon\CarbonImmutable;

final class TaskRequest extends BodyRequest
{
    private ?string $action = null;

    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);
        if (! $this->routeIs('transitionTask')) {
            return $this->user()->can('manage', [$this->attributes->get(WorkOrder::class), $actor]);
        }

        $action = $this->action = JsonBody::action($this);

        return ! in_array($action, Task::ACTIONS, true)
            || $this->user()->can('transition', [$this->attributes->get(Task::class), $actor, $action]);
    }

    protected function fields(): array
    {
        if ($this->routeIs('transitionTask')) {
            return $this->transitionFields();
        }

        $create = $this->routeIs('createTask');
        $instant = fn ($value) => $value === null ? null : Fields::inputInstant($value);

        return [
            'title' => [$create, Fields::trim(...), fn ($value) => Fields::text($value, 160)],
            'position' => [$create, null, fn ($value) => Fields::integer($value, 1, 1000000)],
            'estimatedMinutes' => [$create, null, self::minutes(...)],
            'hourlyRateMinor' => [$create, null, fn ($value) => Fields::minorAmount($value, 1000000000)],
            'description' => [false, Fields::normaliseLines(...), fn ($value) => $value === null ? null : Fields::text($value, 4000, true)],
            'assigneeId' => [false, null, fn ($value) => $value === null ? null : Fields::id($value)],
            'scheduledStart' => [false, null, $instant],
            'scheduledEnd' => [false, null, $instant],
        ] + ($create ? [] : ['version' => [true, null, Fields::version(...)]]);
    }

    private function transitionFields(): array
    {
        return [
            'version' => [true, null, Fields::version(...)],
            'action' => [true, null, fn ($value) => Fields::enum($value, Task::ACTIONS)],
        ] + match ($this->action) {
            'block', 'cancel' => ['reason' => [true, Fields::normaliseLines(...), fn ($value) => Fields::text($value, 500, true)]],
            'finish' => ['actualMinutes' => [true, null, self::minutes(...)]],
            default => [],
        };
    }

    private static function minutes(mixed $value): ?string
    {
        return Fields::integer($value, 0, 525600);
    }

    protected function passedValidation(): void
    {
        if ($this->routeIs('transitionTask')) {
            return;
        }
        $input = $this->validated();
        if (($this->routeIs('updateTask') && count($input) === 1)
            || array_key_exists('scheduledStart', $input) !== array_key_exists('scheduledEnd', $input)) {
            $this->invalidCombination();
        }

        $task = $this->attributes->get(Task::class);
        $assignee = array_key_exists('assigneeId', $input) ? $input['assigneeId'] : $task?->assignee_membership_id;
        $start = array_key_exists('scheduledStart', $input) ? $input['scheduledStart'] : $task?->scheduled_start;
        $end = array_key_exists('scheduledEnd', $input) ? $input['scheduledEnd'] : $task?->scheduled_end;
        if (($start === null) !== ($end === null)
            || ($start !== null && ($assignee === null || CarbonImmutable::parse($start) >= CarbonImmutable::parse($end)))) {
            $this->invalidCombination();
        }
    }

    public function changes(): array
    {
        $input = $this->validated();
        foreach (['scheduledStart', 'scheduledEnd'] as $field) {
            if (isset($input[$field])) {
                $input[$field] = CarbonImmutable::parse($input[$field])->utc();
            }
        }

        return $input;
    }

    private function invalidCombination(): never
    {
        throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
    }
}
