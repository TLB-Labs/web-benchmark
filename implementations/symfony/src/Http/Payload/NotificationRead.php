<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final readonly class NotificationRead implements Payload
{
    public function __construct(public bool $read)
    {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'read' => new Assert\Sequentially([
                new Assert\NotNull(), new Assert\Type('bool'),
                new Assert\Callback(static function (bool $value, ExecutionContextInterface $context): void {
                    if (!$value) {
                        $context->buildViolation('Use true.')->setCode('invalid_value')->addViolation();
                    }
                }),
            ]),
        ];
    }
}
