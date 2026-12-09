<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class CommentInput
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Length(min: 1, max: 4000)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public string $body;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Valid]
    public CommentParent $parent;
}
