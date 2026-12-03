<?php

declare(strict_types=1);

namespace App\Queue;

use App\Storage\Objects;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

#[AsMessageHandler]
final readonly class DeleteObjectHandler
{
    public function __construct(private Objects $objects)
    {
    }

    public function __invoke(DeleteObject $job): void
    {
        $this->objects->delete($job->objectKey);
    }
}
