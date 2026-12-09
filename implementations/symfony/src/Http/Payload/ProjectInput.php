<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class ProjectInput extends Changes
{
    #[Field('string', [new Assert\Callback([Wire::class, 'id'])])]
    public mixed $customerId = Missing::Value;

    #[Text(160)]
    public mixed $name = Missing::Value;

    #[Number(0, 1000000000000, asString: true)]
    public mixed $budgetMinor = Missing::Value;

    #[Text(4000, optional: true, nullable: true, multiline: true)]
    public mixed $description = Missing::Value;
}
