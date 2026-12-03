<?php

declare(strict_types=1);

namespace App\Report;

use App\Queue\Job;

final readonly class GenerateReport implements Job
{
    public function __construct(private string $id, public int $reportId)
    {
    }

    public function jobId(): string
    {
        return $this->id;
    }
}
