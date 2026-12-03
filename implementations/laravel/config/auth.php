<?php

use App\Models\User;

return [
    'defaults' => ['guard' => 'sanctum'],
    'guards' => [],
    'providers' => ['users' => ['driver' => 'eloquent', 'model' => User::class]],
];
