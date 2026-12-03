from django.urls import path

from directory import views
from jobs import views as job_views
from work import contributions, read_models, views as work_views

from . import health


handler400 = "benchmark.problems.bad_request"
handler404 = "benchmark.problems.not_found"
handler500 = "benchmark.problems.server_error"

urlpatterns = [
    path("_bench/live", health.live),
    path("_bench/ready", health.ready),
    path("register", views.RegistrationView.as_view()),
    path("session", views.SessionView.as_view()),
    path("me", views.MeView.as_view()),
    path("me/memberships", views.MyMembershipsView.as_view()),
    path("organisations/<organisationId>", views.OrganisationDetail.as_view()),
    path("organisations/<organisationId>/memberships", views.Memberships.as_view()),
    path("organisations/<organisationId>/memberships/<membershipId>", views.MembershipDetail.as_view()),
    path("organisations/<organisationId>/roles", views.Roles.as_view()),
    path("organisations/<organisationId>/roles/<roleId>", views.RoleDetail.as_view()),
    path("organisations/<organisationId>/customers", work_views.Customers.as_view()),
    path("organisations/<organisationId>/customers/<customerId>", work_views.CustomerDetail.as_view()),
    path("organisations/<organisationId>/projects", work_views.Projects.as_view()),
    path("organisations/<organisationId>/projects/<projectId>", work_views.ProjectDetail.as_view()),
    path("organisations/<organisationId>/work-orders", work_views.WorkOrders.as_view()),
    path("organisations/<organisationId>/work-orders/<workOrderId>", work_views.WorkOrderDetail.as_view()),
    path("organisations/<organisationId>/work-orders/<workOrderId>/transitions", work_views.WorkOrderTransitions.as_view()),
    path("organisations/<organisationId>/work-orders/<workOrderId>/tasks", work_views.Tasks.as_view()),
    path("organisations/<organisationId>/tasks/<taskId>", work_views.TaskDetail.as_view()),
    path("organisations/<organisationId>/tasks/<taskId>/transitions", work_views.TaskTransitions.as_view()),
    path("organisations/<organisationId>/comments", contributions.Comments.as_view()),
    path("organisations/<organisationId>/comments/<commentId>", contributions.CommentDetail.as_view()),
    path("organisations/<organisationId>/attachments", contributions.Attachments.as_view()),
    path("organisations/<organisationId>/attachments/<attachmentId>", contributions.AttachmentDetail.as_view()),
    path("organisations/<organisationId>/activity-log", read_models.ActivityRecords.as_view()),
    path("organisations/<organisationId>/dashboard", read_models.Dashboard.as_view()),
    path("organisations/<organisationId>/notifications", job_views.Notifications.as_view()),
    path("organisations/<organisationId>/notifications/<notificationId>", job_views.NotificationDetail.as_view()),
    path("organisations/<organisationId>/reports", job_views.Reports.as_view()),
    path("organisations/<organisationId>/reports/<reportId>", job_views.ReportDetail.as_view()),
    path("organisations/<organisationId>/reports/<reportId>/download", job_views.ReportDownload.as_view()),
]
