<?php

declare(strict_types=1);

require '/app/vendor/autoload.php';

const ORGANISATION = 5000000001;
const MEMBER = 5100000001;
const WORK_ORDER = 5300000001;
const INSTANT = '2026-12-03T12:34:56.123456+00:00';

function check(bool $condition, string $description): void
{
    if (!$condition) {
        throw new RuntimeException($description);
    }
}
