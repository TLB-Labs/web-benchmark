<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraint;
use Symfony\Component\Validator\ConstraintValidator;

final class FieldValidator extends ConstraintValidator
{
    public function validate(mixed $value, Constraint $constraint): void
    {
        if ($value === Missing::Value || $value === null) {
            $missing = $value === Missing::Value;
            if ($missing ? !$constraint->optional : !$constraint->nullable) {
                $code = $missing ? 'required' : 'invalid_type';
                $this->context->buildViolation($code)->setCode($code)->addViolation();
            }

            return;
        }
        $this->context->getValidator()->inContext($this->context)->validate($value, $constraint->valueConstraints);
    }
}
