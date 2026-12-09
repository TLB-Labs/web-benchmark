<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\Task;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class TaskTransition extends Changes
{
    #[Number(1, 2147483647)]
    public mixed $version = Missing::Value;

    #[Field('string', [new Assert\Choice(choices: Task::ACTIONS)])]
    public mixed $action = Missing::Value;

    #[Text(500, optional: true, multiline: true)]
    public mixed $reason = Missing::Value;

    #[Number(0, 525600, optional: true)]
    public mixed $actualMinutes = Missing::Value;

    #[Assert\Callback]
    public function actionFields(ExecutionContextInterface $context): void
    {
        if (!in_array($this->action, Task::ACTIONS, true)) {
            return;
        }
        $this->checkActionField($context, 'reason', in_array($this->action, ['block', 'cancel'], true));
        $this->checkActionField($context, 'actualMinutes', $this->action === 'finish');
    }

    private function checkActionField(ExecutionContextInterface $context, string $field, bool $needed): void
    {
        $sent = $this->$field !== Missing::Value;
        if ($sent !== $needed) {
            Wire::violation($context, $needed ? 'required' : 'unknown_field', $field);
        }
    }
}
