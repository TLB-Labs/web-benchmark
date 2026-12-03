<?php

namespace App\Jobs;

use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Queue\Queueable;
use Illuminate\Support\Facades\Storage;

final class DeleteStoredFile implements ShouldQueue
{
    use Queueable;

    public function __construct(public string $objectKey)
    {
        $this->onQueue('file-deletions');
    }

    public function handle(): void
    {
        Storage::disk('attachments')->delete($this->objectKey);
    }
}
