<?php

namespace App\Support;

use App\Models\Attachment;
use Illuminate\Http\UploadedFile;
use Illuminate\Support\Facades\Storage;
use League\Flysystem\FilesystemException;

final class AttachmentObjects
{
    public function write(string $key, UploadedFile $file, string $mediaType): void
    {
        $stream = fopen($file->getPathname(), 'rb');
        if ($stream === false) {
            throw new Problem('internal_error');
        }
        try {
            Storage::disk('attachments')->writeStream($key, $stream, ['ContentType' => $mediaType]);
        } catch (FilesystemException $error) {
            throw Problem::fromStorage($error);
        } finally {
            if (is_resource($stream)) {
                fclose($stream);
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
