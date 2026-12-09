<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class WorkOrderTransition extends Changes
{
    #[Number(1, 2147483647)]
    public mixed $version = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: WorkOrder::ACTIONS)])]
    public mixed $action = Missing::Value;

    #[Text(500, optional: true, multiline: true)]
    public mixed $reason = Missing::Value;

    #[Field('array', [new Assert\Count(min: 1), new Assert\All(constraints: [new Field('string', [new Assert\Callback([Wire::class, 'id'])])]), new Assert\Unique()], optional: true)]
    public mixed $taskIds = Missing::Value;

    #[Assert\Callback]
    public function actionFields(ExecutionContextInterface $context): void
    {
        if (!in_array($this->action, WorkOrder::ACTIONS, true)) {
            return;
        }
        $this->checkActionField($context, 'reason', in_array($this->action, ['cancel', 'refuse_sign_off'], true));
        $this->checkActionField($context, 'taskIds', $this->action === 'refuse_sign_off');
    }

    private function checkActionField(ExecutionContextInterface $context, string $field, bool $needed): void
    {
        $sent = $this->$field !== Missing::Value;
        if ($sent !== $needed) {
            Wire::violation($context, $needed ? 'required' : 'unknown_field', $field);
        }
    }
}
