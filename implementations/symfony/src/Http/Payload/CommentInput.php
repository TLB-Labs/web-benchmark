<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class CommentInput
{
    #[Text(4000, multiline: true)]
    public mixed $body = Missing::Value;

    #[Field(CommentParent::class)]
    #[Assert\Valid]
    public CommentParent|Missing|null $parent = Missing::Value;
}
