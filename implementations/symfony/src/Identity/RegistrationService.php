<?php

declare(strict_types=1);

namespace App\Identity;

use App\Directory\Activity;
use App\Directory\DirectoryLocks;
use App\Directory\DirectoryRepository;
use App\Entity\Membership;
use App\Entity\Organisation;
use App\Entity\PermissionName;
use App\Entity\Role;
use App\Entity\User;
use App\Http\Payload\OrganisationSettings;
use App\Http\Payload\Registration;
use App\Http\Problem;
use DateTimeImmutable;
use DateTimeZone;
use Doctrine\ORM\EntityManagerInterface;
use Symfony\Component\PasswordHasher\Hasher\PasswordHasherFactoryInterface;

final readonly class RegistrationService
{
    private const STARTING_GRANTS = [
        'Administrator' => null,
        'Manager' => [
            'manage_customers', 'manage_projects', 'see_all_work', 'manage_work_orders',
            'approve_work_orders', 'sign_off_work_orders', 'own_work_orders', 'be_assigned_tasks',
            'contribute', 'see_activity_log', 'see_reports',
        ],
        'Technician' => ['be_assigned_tasks', 'contribute'],
        'Viewer' => ['see_all_work', 'see_reports'],
    ];

    public function __construct(
        private EntityManagerInterface $entities,
        private DirectoryRepository $directory,
        private DirectoryLocks $locks,
        private PasswordHasherFactoryInterface $hashers,
        private Activity $activity,
    ) {
    }

    public function register(Registration $input): User
    {
        return $this->entities->wrapInTransaction(function () use ($input): User {
            $this->locks->email($input->email);
            if ($this->directory->userByEmail($input->email) !== null) {
                throw new Problem('duplicate_email');
            }

            $database = $this->entities->getConnection();
            $invitations = $database->fetchAllAssociative(
                <<<'SQL'
                    SELECT id, organisation_id FROM memberships
                    WHERE state = 'invited' AND lower(btrim(invited_email) COLLATE "C") = ?
                    ORDER BY organisation_id
                    SQL,
                [$input->email],
            );

            $requiresOrganisation = $invitations === [];
            $organisation = $input->organisation instanceof OrganisationSettings ? $input->organisation : null;
            if ($requiresOrganisation !== ($organisation !== null)) {
                $code = $organisation === null ? 'required' : 'invalid_combination';
                throw new Problem('validation_failed', [Problem::field('body', '/organisation', $code)]);
            }

            $passwordHash = $this->hashers->getPasswordHasher(User::class)->hash($input->password);
            $now = new DateTimeImmutable('now', new DateTimeZone('UTC'));
            $user = new User($input->name, $input->email, $passwordHash, $now);
            $this->entities->persist($user);

            if ($organisation !== null) {
                $this->foundOrganisation($organisation, $user, $now);
            } else {
                $this->entities->flush();
                foreach ($invitations as $invitation) {
                    $this->locks->organisation((int) $invitation['organisation_id']);
                }
                foreach ($invitations as $invitation) {
                    $membership = $this->directory->membership((int) $invitation['organisation_id'], (int) $invitation['id']);
                    $before = $membership->values();
                    $membership->activate($user, $now);
                    $this->activity->record($membership, 'activated', 'membership', $membership->id, $now, $before, $membership->values());
                }
            }

            return $user;
        });
    }

    private function foundOrganisation(OrganisationSettings $settings, User $user, DateTimeImmutable $now): void
    {
        $organisation = new Organisation($settings->name, $settings->currency, $settings->timeZone, $now);
        $this->entities->persist($organisation);
        $this->entities->flush();

        $roles = [];
        $permissions = $this->directory->permissions(PermissionName::catalogue());
        foreach (self::STARTING_GRANTS as $name => $grants) {
            $selected = $grants === null ? $permissions : array_values(array_filter(
                $permissions, static fn ($permission) => in_array($permission->name->value, $grants, true),
            ));
            $role = new Role($organisation->id, $name, $selected, $grants === null, $now);
            $this->entities->persist($role);
            $roles[$name] = $role;
        }

        $membership = new Membership($organisation->id, $roles['Administrator'], $user, $user->email, $now);
        $this->entities->persist($membership);
        $this->entities->flush();

        $this->entities->getConnection()->insert('work_order_counters', [
            'organisation_id' => $organisation->id, 'last_number' => 0, 'created_at' => $now, 'updated_at' => $now,
        ], ['created_at' => 'precise_timestamp', 'updated_at' => 'precise_timestamp']);
        $this->activity->record($membership, 'created', 'organisation', $organisation->id, $now, null, $organisation->settings());
        foreach ($roles as $role) {
            $this->activity->record($membership, 'created', 'role', $role->id, $now, null, $role->values());
        }
        $this->activity->record($membership, 'created', 'membership', $membership->id, $now, null, $membership->values());
    }
}
