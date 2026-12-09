<?php

declare(strict_types=1);

namespace App\Http\Payload;

use DateTimeImmutable;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class ReportInput extends Changes
{
    #[Field('string', [new Assert\Callback([Wire::class, 'date'])])]
    public mixed $fromDate = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'date'])])]
    public mixed $toDate = Missing::Value;

    #[Field('string', [new Assert\Callback([Wire::class, 'id'])], optional: true, nullable: true)]
    public mixed $projectId = Missing::Value;

    #[Assert\Callback]
    public function dateRange(ExecutionContextInterface $context): void
    {
        if (!is_string($this->fromDate) || !is_string($this->toDate)
            || !Wire::validDate($this->fromDate) || !Wire::validDate($this->toDate)) {
            return;
        }
        if ($this->fromDate > $this->toDate) {
            Wire::violation($context, 'invalid_combination', 'toDate');
        } elseif ((new DateTimeImmutable($this->fromDate.'T00:00:00Z'))->diff(new DateTimeImmutable($this->toDate.'T00:00:00Z'))->days > 365) {
            Wire::violation($context, 'out_of_range', 'toDate');
        }
    }
}
