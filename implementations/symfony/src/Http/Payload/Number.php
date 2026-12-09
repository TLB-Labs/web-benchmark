<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Attribute;
use Symfony\Component\Validator\Constraints as Assert;

#[Attribute(Attribute::TARGET_PROPERTY)]
final class Number extends Field
{
    public function __construct(int $min, int $max, bool $asString = false, bool $optional = false)
    {
        $rules = $asString ? [new Assert\NotBlank(payload: 'invalid_format'), new Assert\Regex(pattern: '/\A(?:0|[1-9][0-9]*)\z/')] : [];
        $rules[] = new Assert\Range(min: $min, max: $max);
        parent::__construct($asString ? 'string' : 'integer', $rules, $optional);
    }
}
