<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Contribution\Parents;
use Symfony\Component\Validator\Constraints as Assert;

final class CommentParent
{
    #[Field('string', [new Assert\Choice(choices: Parents::COMMENTS)])]
    public mixed $type = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])])]
    public mixed $id = Missing::Value;
}
