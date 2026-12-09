package httpapi

import (
	"context"
	"net/http"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/objects"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/auth"
	"go.laravel.com/config"
	"go.laravel.com/db"
	"go.laravel.com/routing"
	"go.laravel.com/web"
)

type Handlers struct {
	Objects     *objects.Store
	TimeZones   map[string]*time.Location
	BusinessNow func() time.Time
}

func (h Handlers) Routes(router *routing.Router, _ *config.Config) {
	route := router.JSON()
	route.Get("/_bench/live", func(*web.Request) *web.Response { return web.NoContent() })
	route.Get("/_bench/ready", ready)

	rejectQuery := web.MiddlewareFunc(noQuery)
	checkJSON := web.MiddlewareFunc(requireJSON)
	route.Middleware(rejectQuery, checkJSON).Post("/register", h.register)
	route.Middleware(rejectQuery, checkJSON).Post("/session", createSession)

	protected := route.Middleware(auth.Via(bearerUser))
	protected.Middleware(rejectQuery).Delete("/session", deleteSession)
	protected.Middleware(rejectQuery).Get("/me", getMe)
	protected.Get("/me/memberships", listMyMemberships)

	org := protected.Prefix("/organisations/{organisationId}")
	read := org.Middleware(directoryRoute{})
	read.Middleware(rejectQuery).Get("/", getOrganisation)
	read.Get("/memberships", listMemberships)
	read.Get("/roles", listRoles)

	org.Middleware(directoryRoute{permission: directory.UpdateOrganisation, access: directoryWrite}, rejectQuery, checkJSON).
		Patch("/", h.updateOrganisation)
	org.Middleware(web.MiddlewareFunc(invitationAccess), rejectQuery, checkJSON).
		Post("/memberships", createMembership)
	org.Middleware(directoryRoute{permission: directory.ManageMemberships, target: "membershipId", access: directoryWrite}, rejectQuery, checkJSON).
		Patch("/memberships/{membershipId}", updateMembership)

	org.Middleware(directoryRoute{permission: directory.ManageRoles, access: directoryWrite}, rejectQuery, checkJSON).
		Post("/roles", createRole)
	role := org.Middleware(directoryRoute{permission: directory.ManageRoles, target: "roleId", access: directoryWrite})
	role.Middleware(rejectQuery, checkJSON).Patch("/roles/{roleId}", updateRole)
	role.Delete("/roles/{roleId}", deleteRole)

	h.workRoutes(org)
	h.collaborationRoutes(org)
}

func (h Handlers) workRoutes(org *routing.Router) {
	rejectQuery := web.MiddlewareFunc(noQuery)
	checkJSON := web.MiddlewareFunc(requireJSON)
	read := org.Middleware(directoryRoute{})
	write := org.Middleware(directoryRoute{access: workWrite})

	read.Get("/customers", listCustomers)
	read.Middleware(workRoute{target: "customerId"}, rejectQuery).Get("/customers/{customerId}", getCustomer)
	org.Middleware(directoryRoute{access: workWrite, permission: work.ManageCustomers}, rejectQuery, checkJSON).
		Post("/customers", createCustomer)
	write.Middleware(workRoute{target: "customerId", manage: true}, rejectQuery, checkJSON).
		Patch("/customers/{customerId}", updateCustomer)

	read.Get("/projects", listProjects)
	read.Middleware(workRoute{target: "projectId"}, rejectQuery).Get("/projects/{projectId}", getProject)
	org.Middleware(directoryRoute{access: workWrite, permission: work.ManageProjects}, rejectQuery, checkJSON).
		Post("/projects", createProject)
	write.Middleware(workRoute{target: "projectId", manage: true}, rejectQuery, checkJSON).
		Patch("/projects/{projectId}", updateProject)

	read.Get("/work-orders", h.listOrders)
	orderRead := read.Middleware(workRoute{target: "workOrderId"})
	orderRead.Middleware(rejectQuery).Get("/work-orders/{workOrderId}", h.getOrder)
	orderRead.Get("/work-orders/{workOrderId}/tasks", listTasks)
	org.Middleware(directoryRoute{access: workWrite, permission: work.ManageWorkOrders}, rejectQuery, checkJSON).
		Post("/work-orders", h.createOrder)
	orderWrite := write.Middleware(workRoute{target: "workOrderId", manage: true}, rejectQuery, checkJSON)
	orderWrite.Patch("/work-orders/{workOrderId}", h.updateOrder)
	orderWrite.Post("/work-orders/{workOrderId}/tasks", createTask)
	write.Middleware(workRoute{target: "workOrderId", transition: true}).
		Post("/work-orders/{workOrderId}/transitions", h.transitionOrder)

	read.Middleware(workRoute{target: "taskId"}, rejectQuery).Get("/tasks/{taskId}", getTask)
	taskWrite := write.Middleware(workRoute{target: "taskId", manage: true})
	taskWrite.Middleware(rejectQuery, checkJSON).Patch("/tasks/{taskId}", updateTask)
	taskWrite.Delete("/tasks/{taskId}", deleteTask)
	write.Middleware(workRoute{target: "taskId", transition: true}).
		Post("/tasks/{taskId}/transitions", transitionTask)
}

func (h Handlers) collaborationRoutes(org *routing.Router) {
	rejectQuery := web.MiddlewareFunc(noQuery)
	checkJSON := web.MiddlewareFunc(requireJSON)
	read := org.Middleware(directoryRoute{})
	write := org.Middleware(directoryRoute{access: workWrite})

	read.Get("/comments", listComments)
	org.Middleware(directoryRoute{access: workWrite, permission: work.Contribute}, rejectQuery, checkJSON).Post("/comments", createComment)
	write.Patch("/comments/{commentId}", commentChange(true))
	write.Delete("/comments/{commentId}", commentChange(false))

	read.Get("/attachments", listAttachments)
	org.Middleware(directoryRoute{permission: work.Contribute}, rejectQuery).
		Handle("POST /attachments", http.HandlerFunc(h.uploadAttachment))
	read.Get("/attachments/{attachmentId}", h.attachmentDownload)
	write.Delete("/attachments/{attachmentId}", deleteAttachment)

	org.Middleware(directoryRoute{permission: "see_activity_log"}).Get("/activity-log", listActivity)
	read.Middleware(rejectQuery).Get("/dashboard", h.dashboard)

	read.Get("/notifications", listNotifications)
	markRead := org.Middleware(directoryRoute{access: notificationWrite})
	markRead.Middleware(rejectQuery, checkJSON).Patch("/notifications", markNotifications)
	markRead.Patch("/notifications/{notificationId}", markNotification)

	org.Middleware(directoryRoute{permission: work.SeeReports}).Get("/reports", listReports)
	org.Middleware(directoryRoute{access: workWrite, permission: work.SeeReports}, rejectQuery, web.MiddlewareFunc(reportKey), checkJSON).
		Post("/reports", createReport)
	read.Get("/reports/{reportId}", getReport)
	read.Get("/reports/{reportId}/download", h.downloadReport)
}

func ready(r *web.Request) *web.Response {
	ctx, cancel := context.WithTimeout(r, time.Second)
	defer cancel()
	if _, err := db.Table("users").Exists(ctx); err != nil {
		return web.Fail(unavailable.with())
	}
	return web.NoContent()
}
