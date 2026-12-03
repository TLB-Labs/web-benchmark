<?php

namespace App\Models;

final class Comment extends Contribution
{
    public const PARENTS = ['work_order', 'task'];

    protected $attributes = ['version' => 1];

    public function memberColumn(): string
    {
        return 'author_membership_id';
    }

    public function activityValues(): array
    {
        return ['parent' => $this->parentReference(), 'authorId' => (string) $this->author_membership_id];
    }
}
