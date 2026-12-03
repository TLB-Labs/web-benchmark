<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Contribution\Parents;
use ArrayObject;

final readonly class CommentInput implements Payload
{
    public function __construct(public string $body, public ?ArrayObject $parent = null, public ?int $version = null)
    {
    }

    public static function fields(Fields $fields): array
    {
        return [
            'body' => Fields::multiline(4000),
            'parent' => Fields::object(self::parentFields()),
        ];
    }

    public static function parentFields(): array
    {
        return ['type' => Fields::choice(Parents::COMMENTS), 'id' => Fields::id()];
    }

    public static function patch(Fields $fields): array
    {
        return ['body' => Fields::multiline(4000), 'version' => Fields::version()];
    }
}
