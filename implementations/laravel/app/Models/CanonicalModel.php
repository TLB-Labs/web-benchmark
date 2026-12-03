<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Model;

abstract class CanonicalModel extends Model
{
    protected $dateFormat = 'Y-m-d H:i:s.uP';
}
