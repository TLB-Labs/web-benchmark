<?php

namespace App\Models;

use App\Support\WorkParent;
use Illuminate\Database\Eloquent\Relations\BelongsTo;

abstract class Contribution extends CanonicalModel
{
    abstract public function memberColumn(): string;

    abstract public function activityValues(): array;

    public function member(): BelongsTo
    {
        return $this->belongsTo(Membership::class, $this->memberColumn());
    }

    public function parentType(): WorkParent
    {
        return match (true) {
            $this->task_id !== null => WorkParent::Task,
            $this->work_order_id !== null => WorkParent::WorkOrder,
            default => WorkParent::Project,
        };
    }

    public function parentReference(): array
    {
        $type = $this->parentType();

        return ['type' => $type->value, 'id' => (string) $this->getAttribute($type->column())];
    }
}
