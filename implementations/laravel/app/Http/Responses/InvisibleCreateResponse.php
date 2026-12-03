<?php

namespace App\Http\Responses;

use Illuminate\Http\Response;

final class InvisibleCreateResponse extends Response
{
    public function __construct()
    {
        parent::__construct('', 201);
    }

    public function isEmpty(): bool
    {
        // Let Symfony prepare this 201 without a response body or media type.
        return true;
    }
}
