<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Models\WorkOrder;
use App\Support\JsonBody;
use App\Support\Problem;

final class WorkOrderRequest extends BodyRequest
{
    private ?string $action = null;

    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);
        $order = $this->attributes->get(WorkOrder::class);

        if ($this->routeIs('createWorkOrder')) {
            return $this->user()->can('create', [WorkOrder::class, $actor]);
        }
        if ($this->routeIs('updateWorkOrder')) {
            return $this->user()->can('manage', [$order, $actor]);
        }

        $action = $this->action = JsonBody::action($this);

        return ! in_array($action, WorkOrder::ACTIONS, true)
            || $this->user()->can('transition', [$order, $actor, $action]);
    }

    protected function fields(): array
    {
        if ($this->routeIs('transitionWorkOrder')) {
            return $this->transitionFields();
        }

        $create = $this->routeIs('createWorkOrder');

        return [
            'title' => [$create, Fields::trim(...), fn ($value) => Fields::text($value, 160)],
            'description' => [false, Fields::normaliseLines(...), fn ($value) => $value === null ? null : Fields::text($value, 4000, true)],
            'ownerId' => [$create, null, Fields::id(...)],
            'priority' => [false, null, fn ($value) => Fields::enum($value, WorkOrder::PRIORITIES)],
            'dueDate' => [false, null, fn ($value) => $value === null ? null : Fields::date($value)],
        ] + ($create
            ? ['projectId' => [true, null, Fields::id(...)]]
            : ['version' => [true, null, Fields::version(...)]]);
    }

    private function transitionFields(): array
    {
        $fields = [
            'version' => [true, null, Fields::version(...)],
            'action' => [true, null, fn ($value) => Fields::enum($value, WorkOrder::ACTIONS)],
        ];
        $action = $this->action;
        if (in_array($action, ['cancel', 'refuse_sign_off'], true)) {
            $fields['reason'] = [true, Fields::normaliseLines(...), fn ($value) => Fields::text($value, 500, true)];
        }
        if ($action === 'refuse_sign_off') {
            $fields['taskIds'] = [true, null, fn ($value) => match (true) {
                ! is_array($value) => 'invalid_type',
                $value === [] => 'out_of_range',
                default => null,
            }];
        }

        return $fields;
    }

    public function rules(): array
    {
        $rules = parent::rules();
        if (isset($rules['taskIds'])) {
            $rules['taskIds.*'] = [new WireValue(Fields::id(...)), 'distinct:strict'];
        }

        return $rules;
    }

    public function messages(): array
    {
        return parent::messages() + ['taskIds.*.distinct' => 'duplicate'];
    }

    protected function passedValidation(): void
    {
        if ($this->routeIs('updateWorkOrder') && count($this->validated()) === 1) {
            throw new Problem('validation_failed', [Problem::field('body', '', 'invalid_combination')]);
        }
    }
}
