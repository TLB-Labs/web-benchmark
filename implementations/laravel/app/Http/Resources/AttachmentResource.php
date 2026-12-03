<?php

namespace App\Http\Resources;

use Illuminate\Http\Request;

final class AttachmentResource extends RecordResource
{
    public function toArray(Request $request): array
    {
        return $this->fields() + [
            'parent' => $this->parentReference(),
            'uploader' => ['id' => (string) $this->uploader_membership_id, 'name' => $this->member->user->name],
            'fileName' => $this->file_name,
            'mediaType' => $this->media_type,
            'sizeBytes' => $this->size_bytes,
        ];
    }
}
