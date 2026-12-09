<?php

declare(strict_types=1);

namespace App\Http\Payload;

final class CommentPatch extends Patch
{
    #[Text(4000, multiline: true)]
    public mixed $body = Missing::Value;
}
