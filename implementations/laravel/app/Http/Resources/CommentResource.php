<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class CommentResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'parent' => $this->parentReference(),
            'author' => ['id' => (string) $this->author_membership_id, 'name' => $this->member->user->name],
            'body' => $this->body,
            'version' => $this->version,
        ];
    }
}
