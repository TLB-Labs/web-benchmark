<?php

namespace App\Models;

final class Task extends CanonicalModel
{
    public const ESTIMATED_VALUE = '(estimated_minutes * hourly_rate_minor + 30) / 60';
    public const ACTUAL_VALUE = '(actual_minutes * hourly_rate_minor + 30) / 60';
}
