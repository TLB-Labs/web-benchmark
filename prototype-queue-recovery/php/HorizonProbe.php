<?php

use Illuminate\Contracts\Queue\ShouldQueue;

require_once __DIR__.'/ProbeEvents.php';

final class HorizonProbe implements ShouldQueue
{
    public function __construct(public string $key, public int $seconds, public bool $fail) {}

    public function handle(): void
    {
        ProbeEvents::run($this->key, $this->seconds, $this->fail);
    }
}
