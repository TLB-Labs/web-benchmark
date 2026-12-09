<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Attribute;
use Symfony\Component\Validator\Constraints as Assert;

#[Attribute(Attribute::TARGET_PROPERTY)]
final class Text extends Field
{
    public function __construct(int $max, bool $optional = false, bool $nullable = false, bool $multiline = false)
    {
        $controls = $multiline
            ? '/[\x{0000}-\x{0008}\x{000B}-\x{001F}\x{007F}-\x{009F}]/u'
            : '/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u';
        parent::__construct('string', [
            new Assert\Length(min: 1, max: $max),
            new Assert\Regex(pattern: $controls, match: false),
            new Assert\Regex(pattern: '/[^\p{Z}\x{0009}-\x{000D}\x{0085}]/u'),
        ], $optional, $nullable);
    }
}
