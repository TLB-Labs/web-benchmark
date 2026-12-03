<?php

declare(strict_types=1);

namespace App\Work;

use App\Directory\Activity;
use App\Entity\Membership;
use App\Entity\Task;
use App\Queue\DeleteObject;
use App\Queue\JobId;
use DateTimeImmutable;
use Doctrine\DBAL\Connection;
use Symfony\Component\Messenger\MessageBusInterface;

final readonly class TaskChildren
{
    public function __construct(private Connection $database, private Activity $activity, private MessageBusInterface $jobs)
    {
    }

    public function delete(Membership $actor, Task $task, DateTimeImmutable $when): void
    {
        $parent = ['parent' => ['type' => 'task', 'id' => (string) $task->id]];
        $criteria = [$task->organisationId, $task->id];
        $comments = $this->database->fetchAllAssociative(
            'DELETE FROM comments WHERE organisation_id = ? AND task_id = ? RETURNING id, author_membership_id',
            $criteria,
        );
        foreach ($comments as $comment) {
            $this->record($actor, $task, $when, 'comment', (int) $comment['id'], $parent + [
                'authorId' => (string) $comment['author_membership_id'],
            ]);
        }

        $attachments = $this->database->fetchAllAssociative(
            'DELETE FROM attachments WHERE organisation_id = ? AND task_id = ?
             RETURNING id, uploader_membership_id, file_name, media_type, size_bytes, object_key',
            $criteria,
        );
        foreach ($attachments as $attachment) {
            $this->jobs->dispatch(new DeleteObject(JobId::generate(), $attachment['object_key']));
            $this->record($actor, $task, $when, 'attachment', (int) $attachment['id'], $parent + [
                'uploaderId' => (string) $attachment['uploader_membership_id'],
                'fileName' => $attachment['file_name'],
                'mediaType' => $attachment['media_type'],
                'sizeBytes' => (int) $attachment['size_bytes'],
            ]);
        }
    }

    private function record(Membership $actor, Task $task, DateTimeImmutable $when, string $type, int $id, array $before): void
    {
        $this->activity->record($actor, 'deleted', $type, $id, $when, $before, null, 'task', $task->id, $task->workOrder->id);
    }
}
