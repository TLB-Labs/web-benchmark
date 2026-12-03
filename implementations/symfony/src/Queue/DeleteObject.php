<?php

declare(strict_types=1);

namespace App\Queue;

final readonly class DeleteObject implements Job
{
    public function __construct(private string $id, public string $objectKey)
    {
    }

    public function jobId(): string
    {
        return $this->id;
    }
}
