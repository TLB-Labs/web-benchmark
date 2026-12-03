<?php

namespace App\Http\Requests;

use App\Models\Comment;
use App\Models\Contribution;
use App\Models\Membership;
use ArrayObject;

final class CommentRequest extends BodyRequest
{
    public function authorize(): bool
    {
        $actor = $this->attributes->get(Membership::class);

        return $this->routeIs('createComment')
            ? $this->user()->can('create', [Comment::class, $actor])
            : $this->user()->can('update', [$this->attributes->get(Contribution::class), $actor]);
    }

    protected function fields(): array
    {
        return [
            'body' => [true, Fields::normaliseLines(...), fn ($value) => Fields::text($value, 4000, true)],
        ] + ($this->routeIs('createComment') ? [
            'parent' => [true, null, fn ($value) => $value instanceof ArrayObject ? null : 'invalid_type', [
                'type' => [true, null, fn ($value) => Fields::enum($value, Comment::PARENTS)],
                'id' => [true, null, Fields::id(...)],
            ]],
        ] : ['version' => [true, null, Fields::version(...)]]);
    }
}
