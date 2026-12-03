<?php

namespace App\Support;

use App\Http\Requests\AttachmentUpload;
use App\Models\Attachment;
use Aws\Exception\AwsException;
use Illuminate\Support\Facades\Storage;
use League\Flysystem\FilesystemException;

final class AttachmentObjects
{
    public function write(string $key, AttachmentUpload $upload): void
    {
        try {
            Storage::disk('attachments')->writeStream($key, $upload->stream, ['ContentType' => $upload->mediaType]);
        } catch (FilesystemException $error) {
            throw self::storageProblem($error);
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
            throw self::storageProblem($error);
        }
    }

    private static function storageProblem(FilesystemException $error): Problem
    {
        $cause = $error->getPrevious();
        $temporary = $cause instanceof AwsException && (
            $cause->isConnectionError() || $cause->getStatusCode() >= 500 || $cause->getStatusCode() === 429
        );

        return new Problem($temporary ? 'service_unavailable' : 'internal_error');
    }
}
