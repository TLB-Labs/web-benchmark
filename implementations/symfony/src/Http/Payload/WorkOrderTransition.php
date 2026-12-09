<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\WorkOrder;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class WorkOrderTransition
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Choice(choices: WorkOrder::ACTIONS)]
    public string $action;

    #[Assert\Length(min: 1, max: 500)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public string $reason;

    #[Assert\Count(min: 1)]
    #[Assert\All(constraints: [new Assert\Sequentially([new Assert\NotNull(payload: 'invalid_type'), new Assert\Type('string'), new Assert\Callback([InputRules::class, 'id'])])])]
    #[Assert\Unique()]
    public array $taskIds;

    #[Assert\Callback]
    public function actionFields(ExecutionContextInterface $context): void
    {
        if (!isset($this->action) || !in_array($this->action, WorkOrder::ACTIONS, true)) {
            return;
        }
        $this->checkActionField($context, 'reason', in_array($this->action, ['cancel', 'refuse_sign_off'], true));
        $this->checkActionField($context, 'taskIds', $this->action === 'refuse_sign_off');
    }

    private function checkActionField(ExecutionContextInterface $context, string $field, bool $needed): void
    {
        $sent = isset($this->$field);
        if ($sent !== $needed) {
            InputRules::violation($context, $needed ? 'required' : 'unknown_field', $field);
        }
    }
}
