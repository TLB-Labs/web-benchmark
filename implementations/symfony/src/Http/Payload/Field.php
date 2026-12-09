<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Attribute;
use Symfony\Component\Validator\Constraint;
use Symfony\Component\Validator\Constraints as Assert;

#[Attribute(Attribute::TARGET_PROPERTY)]
class Field extends Constraint
{
    public readonly Assert\Sequentially $valueConstraints;

    /** @param list<Constraint> $rules */
    public function __construct(
        string $type,
        array $rules = [],
        public readonly bool $optional = false,
        public readonly bool $nullable = false,
    ) {
        parent::__construct();
        $this->valueConstraints = new Assert\Sequentially([new Assert\Type($type), ...$rules]);
    }

    public function validatedBy(): string
    {
        return FieldValidator::class;
    }
}
