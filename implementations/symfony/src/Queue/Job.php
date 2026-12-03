<?php

declare(strict_types=1);

namespace App\Queue;

interface Job
{
    public function jobId(): string;
}
