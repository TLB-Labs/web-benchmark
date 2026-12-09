<?php

declare(strict_types=1);

namespace App\Http\Payload;

use DateTimeImmutable;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class ReportInput
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'date'])]
    public string $fromDate;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Callback([InputRules::class, 'date'])]
    public string $toDate;

    #[Assert\Callback([InputRules::class, 'id'])]
    public ?string $projectId;

    #[Assert\Callback]
    public function dateRange(ExecutionContextInterface $context): void
    {
        if (!isset($this->fromDate, $this->toDate)
            || !InputRules::validDate($this->fromDate) || !InputRules::validDate($this->toDate)) {
            return;
        }
        if ($this->fromDate > $this->toDate) {
            InputRules::violation($context, 'invalid_combination', 'toDate');
        } elseif ((new DateTimeImmutable($this->fromDate.'T00:00:00Z'))->diff(new DateTimeImmutable($this->toDate.'T00:00:00Z'))->days > 365) {
            InputRules::violation($context, 'out_of_range', 'toDate');
        }
    }
}
