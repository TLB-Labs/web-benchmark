<?php

declare(strict_types=1);

namespace App\Entity;

enum PermissionName: string
{
    case UpdateOrganisation = 'update_organisation';
    case ManageMemberships = 'manage_memberships';
    case ManageRoles = 'manage_roles';
    case ManageCustomers = 'manage_customers';
    case ManageProjects = 'manage_projects';
    case SeeAllWork = 'see_all_work';
    case ManageWorkOrders = 'manage_work_orders';
    case ApproveWorkOrders = 'approve_work_orders';
    case SignOffWorkOrders = 'sign_off_work_orders';
    case OwnWorkOrders = 'own_work_orders';
    case BeAssignedTasks = 'be_assigned_tasks';
    case Contribute = 'contribute';
    case SeeActivityLog = 'see_activity_log';
    case SeeReports = 'see_reports';

    /** @return list<string> */
    public static function catalogue(): array
    {
        return array_column(self::cases(), 'value');
    }
}
