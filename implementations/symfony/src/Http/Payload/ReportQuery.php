<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\Report;
use Symfony\Component\Validator\Constraints as Assert;

final class ReportQuery extends PageQuery
{
    #[Assert\Choice(choices: Report::STATES)]
    public string $state;
}
