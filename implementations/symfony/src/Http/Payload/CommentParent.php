<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Contribution\Parents;
use Symfony\Component\Validator\Constraints as Assert;

final class CommentParent
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Choice(choices: Parents::COMMENTS)]
    public string $type;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'id'])]
    public string $id;
}
