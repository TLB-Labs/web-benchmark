<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;

final class CustomerPatch extends Patch
{
    #[Text(160, optional: true)]
    public mixed $name = Missing::Value;

    #[Text(120, optional: true, nullable: true)]
    public mixed $contactName = Missing::Value;

    #[Field('string', [
        new Assert\Length(max: 254, countUnit: Assert\Length::COUNT_BYTES),
        new Assert\NotBlank(payload: 'invalid_format'),
        new Assert\Regex(Wire::EMAIL),
    ], optional: true, nullable: true)]
    public mixed $email = Missing::Value;

    #[Field('string', [
        new Assert\NotBlank(payload: 'invalid_format'),
        new Assert\Regex('/\A\+[1-9][0-9]{1,14}\z/'),
    ], optional: true, nullable: true)]
    public mixed $phone = Missing::Value;

    #[Text(500, optional: true, nullable: true, multiline: true)]
    public mixed $postalAddress = Missing::Value;

    #[Text(4000, optional: true, nullable: true, multiline: true)]
    public mixed $notes = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: ['active', 'archived'])], optional: true)]
    public mixed $state = Missing::Value;
}
