<?php

namespace App\Support;

use Carbon\CarbonImmutable;

final class BusinessClock
{
    public function now(): CarbonImmutable
    {
        $instant = env('WB_BUSINESS_NOW');

        return $instant ? CarbonImmutable::parse($instant)->utc() : CarbonImmutable::now('UTC');
    }
}
