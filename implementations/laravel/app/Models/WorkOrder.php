<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Builder;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;

final class WorkOrder extends CanonicalModel
{
    public const STATES = ['draft', 'approved', 'in_progress', 'completed', 'closed', 'cancelled'];
    public const OPEN_STATES = ['draft', 'approved', 'in_progress'];
    public const PRIORITIES = ['low', 'normal', 'high', 'urgent'];
    public const ACTIONS = ['approve', 'complete', 'sign_off', 'refuse_sign_off', 'cancel'];
    public const EDITABLE = [
        'title' => 'title', 'description' => 'description', 'ownerId' => 'owner_membership_id',
        'priority' => 'priority', 'dueDate' => 'due_date',
    ];
    public const ACTIVITY = self::EDITABLE + [
        'number' => 'number', 'projectId' => 'project_id', 'state' => 'state',
        'lastReason' => 'last_reason', 'closedAt' => 'closed_at',
    ];

    protected $attributes = [
        'version' => 1, 'state' => 'draft', 'priority' => 'normal',
        'description' => null, 'due_date' => null, 'last_reason' => null, 'closed_at' => null,
    ];

    protected $casts = [
        'number' => 'integer', 'project_id' => 'string', 'owner_membership_id' => 'string',
        'approved_at' => 'immutable_datetime', 'closed_at' => 'immutable_datetime',
    ];

    public function project(): BelongsTo
    {
        return $this->belongsTo(Project::class);
    }

    public function owner(): BelongsTo
    {
        return $this->belongsTo(Membership::class, 'owner_membership_id');
    }

    public function tasks(): HasMany
    {
        return $this->hasMany(Task::class);
    }

    public function scopeVisibleTo(Builder $query, Membership $actor): void
    {
        $query->where('work_orders.organisation_id', $actor->organisation_id);
        if (! $actor->role->grants('see_all_work')) {
            $owned = self::query()->where('organisation_id', $actor->organisation_id)
                ->where('owner_membership_id', $actor->id)->select('id');
            $assigned = Task::query()->where('organisation_id', $actor->organisation_id)
                ->where('assignee_membership_id', $actor->id)->select('work_order_id');
            $query->whereIn('work_orders.id', $owned->toBase()->union($assigned->toBase()));
        }
    }

    public static function findForWrite(Membership $actor, string $id, bool $shared = false): self
    {
        $query = self::query()->visibleTo($actor);
        $order = (clone $query)->lock($shared ? 'for share' : 'for no key update')->findOrFail($id);
        // The visibility subquery may have run before a concurrent assignment committed.
        if (! $actor->role->grants('see_all_work')) {
            $query->whereKey($id)->firstOrFail(['id']);
        }

        return $order;
    }

    public function scopeMatchingSearch(Builder $query, string $search): void
    {
        $query->where(function (Builder $matches) use ($search): void {
            $literal = strtr(strtolower($search), ['!' => '!!', '%' => '!%', '_' => '!_']);
            $matches->whereRaw(
                <<<'SQL'
                translate(title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C" LIKE ? ESCAPE '!'
                SQL,
                ['%'.$literal.'%'],
            );
            if (preg_match('/\A[1-9][0-9]{0,15}\z/', $search) && $search <= 9007199254740991) {
                $matches->orWhere('number', $search);
            }
        });
    }

    public function overdue(string $today): bool
    {
        return $this->due_date !== null && $this->due_date < $today
            && in_array($this->state, self::OPEN_STATES, true);
    }
}
