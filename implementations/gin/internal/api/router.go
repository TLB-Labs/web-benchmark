package api

import (
	"context"
	"errors"
	"log/slog"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/clock"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/identity"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/objectstore"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

type server struct {
	pool     *pgxpool.Pool
	queries  *db.Queries
	identity *identity.Service
	log      *slog.Logger
	zones    map[string]bool
	clock    clock.Clock
	queue    *jobs.Client
	objects  *objectstore.Store
}

func New(pool *pgxpool.Pool, logger *slog.Logger, timeZones string, bcryptConcurrency int, businessClock clock.Clock, queue *jobs.Client, objects *objectstore.Store) (*gin.Engine, error) {
	queries := db.New(pool)
	identities, err := identity.New(queries, bcryptConcurrency)
	if err != nil {
		return nil, err
	}
	s := &server{
		pool: pool, queries: queries, identity: identities, log: logger,
		zones: make(map[string]bool), clock: businessClock, queue: queue, objects: objects,
	}
	for zone := range strings.FieldsSeq(timeZones) {
		s.zones[zone] = true
	}

	gin.SetMode(gin.ReleaseMode)
	router := gin.New()
	router.MaxMultipartMemory = multipartMemory
	// Keep the escaped segments so IDs are decoded once with PathUnescape.
	router.UseEscapedPath = true
	router.UnescapePathValues = false
	router.RedirectTrailingSlash = false
	// The shared nginx upstream connects over IPv4 loopback. It supplies the
	// request ID. This entry has no use for forwarded client IP headers.
	if err := router.SetTrustedProxies([]string{"127.0.0.1"}); err != nil {
		return nil, err
	}
	router.ForwardedByClientIP = false
	router.Use(recoverRequests(logger))
	router.NoRoute(func(c *gin.Context) { writeProblem(c, notFound.error()) })
	router.GET("/_bench/live", func(c *gin.Context) { c.Status(204) })
	router.GET("/_bench/ready", s.respond(s.ready))
	router.POST("/register", s.respond(s.register))
	router.POST("/session", s.respond(s.createSession))

	protected := router.Group("", s.authenticate)
	protected.DELETE("/session", s.respond(s.deleteSession))
	protected.GET("/me", s.respond(s.getMe))
	protected.GET("/me/memberships", s.respond(s.listMyMemberships))

	org := protected.Group("/organisations/:organisationId")
	org.GET("", s.organisation(snapshot, s.getOrganisation))
	org.PATCH("", s.organisation(write, s.updateOrganisation))
	org.GET("/memberships", s.organisation(snapshot, s.listMemberships))
	org.POST("/memberships", s.organisation(inviting, s.createMembership))
	org.PATCH("/memberships/:membershipId", s.organisation(write, s.updateMembership))
	org.GET("/roles", s.organisation(snapshot, s.listRoles))
	org.POST("/roles", s.organisation(write, s.createRole))
	org.PATCH("/roles/:roleId", s.organisation(write, s.updateRole))
	org.DELETE("/roles/:roleId", s.organisation(write, s.deleteRole))

	customers := org.Group("/customers")
	customers.GET("", s.organisation(snapshot, s.listCustomers))
	customers.POST("", s.organisation(workWrite, s.createCustomer))
	customers.GET("/:customerId", s.organisation(snapshot, s.getCustomer))
	customers.PATCH("/:customerId", s.organisation(workWrite, s.updateCustomer))

	projects := org.Group("/projects")
	projects.GET("", s.organisation(snapshot, s.listProjects))
	projects.POST("", s.organisation(workWrite, s.createProject))
	projects.GET("/:projectId", s.organisation(snapshot, s.getProject))
	projects.PATCH("/:projectId", s.organisation(workWrite, s.updateProject))

	orders := org.Group("/work-orders")
	orders.GET("", s.organisation(snapshot, s.listWorkOrders))
	orders.POST("", s.organisation(workWrite, s.createWorkOrder))
	orders.GET("/:workOrderId", s.organisation(snapshot, s.getWorkOrder))
	orders.PATCH("/:workOrderId", s.organisation(workWrite, s.updateWorkOrder))
	orders.POST("/:workOrderId/transitions", s.organisation(workWrite, s.transitionWorkOrder))
	orders.GET("/:workOrderId/tasks", s.organisation(snapshot, s.listTasks))
	orders.POST("/:workOrderId/tasks", s.organisation(workWrite, s.createTask))

	tasks := org.Group("/tasks/:taskId")
	tasks.GET("", s.organisation(snapshot, s.getTask))
	tasks.PATCH("", s.organisation(workWrite, s.updateTask))
	tasks.DELETE("", s.organisation(workWrite, s.deleteTask))
	tasks.POST("/transitions", s.organisation(workWrite, s.transitionTask))
	s.registerCollaborationRoutes(org)
	return router, nil
}

type result struct {
	status   int
	value    any
	location string
	file     *download
}

func ok(value any) result { return result{status: 200, value: value} }

func (s *server) respond(handle func(*gin.Context) (result, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		response, err := handle(c)
		if err != nil {
			s.fail(c, err)
			return
		}
		if response.file != nil {
			if err := s.stream(c, *response.file); err != nil {
				s.fail(c, err)
			}
			return
		}
		if response.location != "" {
			c.Header("Location", response.location)
		}
		if response.value == nil {
			c.Status(response.status)
			return
		}
		c.JSON(response.status, response.value)
	}
}

func (s *server) ready(c *gin.Context) (result, error) {
	ctx, cancel := context.WithTimeout(c.Request.Context(), time.Second)
	defer cancel()
	if err := s.pool.Ping(ctx); err != nil {
		return result{}, unavailable.error()
	}
	return result{status: 204}, nil
}

var requestIDPattern = regexp.MustCompile(`^[a-f0-9]{32}$`)

func requestID(c *gin.Context) string {
	id := c.GetHeader("X-Request-Id")
	if requestIDPattern.MatchString(id) {
		return id
	}
	return ""
}

type contextKey uint8

const principalKey contextKey = 0

func (s *server) authenticate(c *gin.Context) {
	principal, err := s.identity.Authenticate(c.Request.Context(), c.Request.Header.Values("Authorization"))
	if errors.Is(err, identity.ErrSession) {
		err = unauthenticated.error()
	}
	if err != nil {
		s.fail(c, err)
		return
	}
	c.Set(principalKey, principal)
	c.Next()
}

func principal(c *gin.Context) identity.Principal {
	return c.MustGet(principalKey).(identity.Principal)
}

type organisationScope struct {
	id, userID int64
	actor      db.ActorMembershipRow
	queries    *db.Queries
	tx         pgx.Tx
	workWrite  bool
}

func (o *organisationScope) loadActor(ctx context.Context) error {
	actor, err := o.queries.ActorMembership(ctx, db.ActorMembershipParams{OrganisationID: o.id, UserID: &o.userID})
	o.actor = actor
	return err
}

func (o *organisationScope) lock(ctx context.Context) error {
	if _, err := o.queries.LockOrganisation(ctx, o.id); err != nil {
		return visibleRecord(err)
	}
	// A queued writer must authorise against the grants after earlier
	// commands commit, including a grant revoked while waiting.
	return visibleRecord(o.loadActor(ctx))
}

func (o *organisationScope) has(permission string) bool {
	return slices.Contains(o.actor.Grants, permission)
}

func (o *organisationScope) require(permission string) error {
	if !o.has(permission) {
		return forbidden.error()
	}
	return nil
}

func (o *organisationScope) mayDelegate(grants []string) error {
	for _, grant := range grants {
		if !o.has(grant) {
			return forbidden.error()
		}
	}
	return nil
}

type orgAccess uint8

const (
	snapshot orgAccess = iota
	write
	workWrite
	markRead
	inviting // invitation creation takes the email lock before the organisation lock
)

var readSnapshot = pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly}

func (s *server) organisation(access orgAccess, handle func(*gin.Context, *organisationScope) (result, error)) gin.HandlerFunc {
	return s.respond(func(c *gin.Context) (result, error) {
		return s.inOrganisation(c, access, handle)
	})
}

func (s *server) inOrganisation(c *gin.Context, access orgAccess, handle func(*gin.Context, *organisationScope) (result, error)) (result, error) {
	id, err := pathID(c, "organisationId")
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	var options pgx.TxOptions
	if access == snapshot {
		options = readSnapshot
	}
	return s.transaction(ctx, options, func(tx pgx.Tx, q *db.Queries) (result, error) {
		org := &organisationScope{id: id, userID: principal(c).UserID, queries: q, tx: tx, workWrite: access == workWrite}
		if err := org.loadActor(ctx); err != nil {
			return result{}, visibleRecord(err)
		}
		switch access {
		case write:
			if err := org.lock(ctx); err != nil {
				return result{}, err
			}
		case workWrite:
			if _, err := org.queries.ShareOrganisation(ctx, id); err != nil {
				return result{}, visibleRecord(err)
			}
			if err := org.loadActor(ctx); err != nil {
				return result{}, visibleRecord(err)
			}
		}
		return handle(c, org)
	})
}

func (s *server) transaction(ctx context.Context, options pgx.TxOptions, command func(pgx.Tx, *db.Queries) (result, error)) (result, error) {
	var out result
	err := pgx.BeginTxFunc(ctx, s.pool, options, func(tx pgx.Tx) error {
		var err error
		out, err = command(tx, s.queries.WithTx(tx))
		return err
	})
	return out, err
}

func commandTime() time.Time { return time.Now().UTC().Truncate(time.Microsecond) }
