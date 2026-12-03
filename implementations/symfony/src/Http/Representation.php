<?php

declare(strict_types=1);

namespace App\Http;

use App\Entity\ActivityRecord;
use App\Entity\Attachment;
use App\Entity\Comment;
use App\Entity\Customer;
use App\Entity\Report;
use App\Entity\Project;
use App\Entity\Task;
use App\Entity\WorkOrder;
use App\Entity\Membership;
use App\Entity\Notification;
use App\Entity\Organisation;
use App\Entity\Role;
use App\Entity\User;
use DateTimeImmutable;
use DateTimeZone;

final class Representation
{
    public static function instant(DateTimeImmutable $instant): string
    {
        return $instant->setTimezone(new DateTimeZone('UTC'))->format('Y-m-d\TH:i:s.v\Z');
    }

    public static function user(User $user): array
    {
        return self::record($user) + ['name' => $user->name, 'email' => strtolower($user->email)];
    }

    public static function organisation(Organisation $organisation): array
    {
        return self::record($organisation) + $organisation->settings();
    }

    public static function role(Role $role): array
    {
        return self::record($role) + $role->values();
    }

    public static function membership(Membership $membership, bool $showEmail = false): array
    {
        $body = self::record($membership) + [
            'userId' => $membership->user === null ? null : (string) $membership->user->id,
            'name' => $membership->user?->name,
            'role' => ['id' => (string) $membership->role->id, 'name' => $membership->role->name],
            'state' => $membership->state->value,
        ];
        if ($showEmail) {
            $body['email'] = $membership->email();
        }

        return $body;
    }

    public static function memberReference(Membership $membership): array
    {
        return ['id' => (string) $membership->id, 'name' => $membership->user->name];
    }

    public static function record(User|Organisation|Role|Membership|Customer|Project|WorkOrder|Task|Comment|Attachment|ActivityRecord|Notification|Report $record): array
    {
        $fields = [
            'id' => (string) $record->id,
            'createdAt' => self::instant($record->createdAt),
            'updatedAt' => self::instant($record->updatedAt),
        ];
        if (isset($record->version)) {
            $fields['version'] = $record->version;
        }

        return $fields;
    }
}
