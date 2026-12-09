<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

abstract class Patch extends Changes
{
    #[Number(1, 2147483647)]
    public mixed $version = Missing::Value;

    #[Assert\Callback]
    public function requireChange(ExecutionContextInterface $context): void
    {
        if ($this->version !== Missing::Value && count($this->fields()) === 1) {
            Wire::violation($context, 'invalid_combination');
        }
    }
}
