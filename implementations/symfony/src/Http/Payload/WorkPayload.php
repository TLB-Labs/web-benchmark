<?php

declare(strict_types=1);

namespace App\Http\Payload;

use Symfony\Component\Validator\Constraints\Optional;

abstract readonly class WorkPayload implements Payload
{
    public array $changes;

    public function __construct(mixed ...$changes)
    {
        $this->changes = $changes;
    }

    public static function patchFields(Fields $fields): array
    {
        $editable = array_diff_key(static::fields($fields), ['projectId' => true, 'customerId' => true]);

        return ['version' => Fields::version()] + array_map(
            static fn ($field) => $field instanceof Optional ? $field : new Optional($field),
            $editable,
        );
    }
}
