<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Http\Problem;
use DateTimeImmutable;
use DateTimeZone;
use Symfony\Component\Validator\Constraints as Assert;

final readonly class ReportInput implements Payload
{
    public DateTimeImmutable $fromDate;
    public DateTimeImmutable $toDate;

    public function __construct(string $fromDate, string $toDate, public ?string $projectId = null)
    {
        $utc = new DateTimeZone('UTC');
        $this->fromDate = new DateTimeImmutable($fromDate, $utc);
        $this->toDate = new DateTimeImmutable($toDate, $utc);
        $error = match (true) {
            $this->fromDate > $this->toDate => 'invalid_combination',
            $this->fromDate->diff($this->toDate)->days > 365 => 'out_of_range',
            default => null,
        };
        if ($error !== null) {
            throw new Problem('validation_failed', [Problem::field('body', '/toDate', $error)]);
        }
    }

    public static function fields(Fields $fields): array
    {
        return [
            'fromDate' => Fields::date(),
            'toDate' => Fields::date(),
            'projectId' => new Assert\Optional(Fields::nullable(Fields::id())),
        ];
    }
}
