package httpapi

import (
	"context"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"go.laravel.com/auth"
	"go.laravel.com/config"
	"go.laravel.com/db"
	"go.laravel.com/routing"
	"go.laravel.com/web"
)

type Handlers struct {
	TimeZones map[string]bool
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

	org.Middleware(directoryRoute{permission: directory.UpdateOrganisation, write: true}, rejectQuery, checkJSON).
		Patch("/", h.updateOrganisation)
	org.Middleware(web.MiddlewareFunc(invitationAccess), rejectQuery, checkJSON).
		Post("/memberships", createMembership)
	org.Middleware(directoryRoute{permission: directory.ManageMemberships, target: "membershipId", write: true}, rejectQuery, checkJSON).
		Patch("/memberships/{membershipId}", updateMembership)

	org.Middleware(directoryRoute{permission: directory.ManageRoles, write: true}, rejectQuery, checkJSON).
		Post("/roles", createRole)
	role := org.Middleware(directoryRoute{permission: directory.ManageRoles, target: "roleId", write: true})
	role.Middleware(rejectQuery, checkJSON).Patch("/roles/{roleId}", updateRole)
	role.Delete("/roles/{roleId}", deleteRole)
}

func ready(r *web.Request) *web.Response {
	ctx, cancel := context.WithTimeout(r, time.Second)
	defer cancel()
	if _, err := db.Table("users").Exists(ctx); err != nil {
		return web.Fail(unavailable.with())
	}
	return web.NoContent()
}
