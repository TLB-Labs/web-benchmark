<?php

namespace App\Models;

final class Organisation extends CanonicalModel
{
    protected $fillable = ['name', 'currency', 'time_zone'];
    protected $attributes = ['version' => 1];
}
