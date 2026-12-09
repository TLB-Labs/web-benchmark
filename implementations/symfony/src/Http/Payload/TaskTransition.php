<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\Task;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final class TaskTransition
{
    #[Assert\NotNull(payload: 'required')]
    #[Assert\Range(min: 1, max: 2147483647)]
    public int $version;

    #[Assert\NotNull(payload: 'required')]
    #[Assert\Choice(choices: Task::ACTIONS)]
    public string $action;

    #[Assert\Length(min: 1, max: 500)]
    #[Assert\Regex(InputRules::MULTILINE)]
    public string $reason;

    #[Assert\Range(min: 0, max: 525600)]
    public int $actualMinutes;

    #[Assert\Callback]
    public function actionFields(ExecutionContextInterface $context): void
    {
        if (!isset($this->action) || !in_array($this->action, Task::ACTIONS, true)) {
            return;
        }
        $this->checkActionField($context, 'reason', in_array($this->action, ['block', 'cancel'], true));
        $this->checkActionField($context, 'actualMinutes', $this->action === 'finish');
    }

    private function checkActionField(ExecutionContextInterface $context, string $field, bool $needed): void
    {
        $sent = isset($this->$field);
        if ($sent !== $needed) {
            InputRules::violation($context, $needed ? 'required' : 'unknown_field', $field);
        }
    }
}
