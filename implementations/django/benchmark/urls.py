from django.urls import path

from directory import views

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
]
