<?php

namespace App\Http\Resources;

use DateTimeInterface;
use Illuminate\Http\Resources\Json\JsonResource;

abstract class RecordResource extends JsonResource
{
    public static $wrap = null;

    public static function instant(DateTimeInterface $value): string
    {
        return $value->format('Y-m-d\TH:i:s.v\Z');
    }

    protected function fields(): array
    {
        return [
            'id' => (string) $this->id,
            'createdAt' => self::instant($this->created_at),
            'updatedAt' => self::instant($this->updated_at),
        ];
    }
}
