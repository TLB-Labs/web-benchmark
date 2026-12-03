<?php

namespace App\Support;

use App\Http\Requests\AttachmentUpload;
use App\Models\Attachment;
use Illuminate\Support\Facades\Storage;
use League\Flysystem\FilesystemException;

final class AttachmentObjects
{
    public function write(string $key, AttachmentUpload $upload): void
    {
        try {
            Storage::disk('attachments')->writeStream($key, $upload->stream, ['ContentType' => $upload->mediaType]);
        } catch (FilesystemException $error) {
            throw Problem::fromStorage($error);
        } finally {
            if (is_resource($upload->stream)) {
                fclose($upload->stream);
            }
        }
    }

    /** @return resource */
    public function read(Attachment $attachment)
    {
        try {
            return Storage::disk('attachments')->readStream($attachment->object_key);
        } catch (FilesystemException $error) {
            throw Problem::fromStorage($error);
        }
    }
}
