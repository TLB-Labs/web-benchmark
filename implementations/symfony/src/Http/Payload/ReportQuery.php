<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\Report;
use Symfony\Component\Validator\Constraints as Assert;

final class ReportQuery extends PageQuery
{
    #[Field('string', [new Assert\Choice(choices: Report::STATES)], optional: true)]
    public mixed $state = Missing::Value;
}
