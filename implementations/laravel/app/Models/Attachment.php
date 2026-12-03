<?php

namespace App\Models;

final class Attachment extends Contribution
{
    public const PARENTS = ['project', 'work_order', 'task'];

    public function memberColumn(): string
    {
        return 'uploader_membership_id';
    }

    public function activityValues(): array
    {
        return [
            'parent' => $this->parentReference(),
            'uploaderId' => (string) $this->uploader_membership_id,
            'fileName' => $this->file_name,
            'mediaType' => $this->media_type,
            'sizeBytes' => $this->size_bytes,
        ];
    }
}
