package api

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/objectstore"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

type Server struct {
	pool          *pgxpool.Pool
	queries       *db.Queries
	queue         *jobs.Client
	objects       *objectstore.Store
	log           *slog.Logger
	timeZones     map[string]bool
	passwordSlots chan struct{}
	dummyHash     []byte
	clock         Clock
}

type response struct {
	status   int
	body     any
	location string
	file     *download
}

type endpoint func(*http.Request) (response, error)

func New(pool *pgxpool.Pool, log *slog.Logger, zoneInventory string, passwordConcurrency int, clock Clock, queue *jobs.Client, objects *objectstore.Store) (http.Handler, error) {
	dummyHash, err := hashPassword("unused")
	if err != nil {
		return nil, err
	}
	s := &Server{
		pool: pool, queries: db.New(pool), log: log, queue: queue, objects: objects,
		timeZones: make(map[string]bool), passwordSlots: make(chan struct{}, passwordConcurrency), dummyHash: []byte(dummyHash), clock: clock,
	}
	for zone := range strings.FieldsSeq(zoneInventory) {
		s.timeZones[zone] = true
	}
	const org = "/organisations/{organisationId}"
	mux := http.NewServeMux()
	mux.HandleFunc("GET /_bench/live", s.serve(func(r *http.Request) (response, error) {
		return response{status: http.StatusNoContent}, nil
	}))
	mux.HandleFunc("GET /_bench/ready", s.serve(s.ready))
	mux.HandleFunc("POST /register", s.serve(s.register))
	mux.HandleFunc("POST /session", s.serve(s.createSession))
	mux.HandleFunc("DELETE /session", s.serve(s.authenticated(s.deleteSession)))
	mux.HandleFunc("GET /me", s.serve(s.authenticated(s.getMe)))
	mux.HandleFunc("GET /me/memberships", s.serve(s.authenticated(s.listMyMemberships)))
	mux.HandleFunc("GET "+org, s.serve(s.organisation(readOnly, s.getOrganisation)))
	mux.HandleFunc("PATCH "+org, s.serve(s.organisation(lockOrganisation, s.updateOrganisation)))
	mux.HandleFunc("GET "+org+"/memberships", s.serve(s.organisation(readOnly, s.listMemberships)))
	mux.HandleFunc("POST "+org+"/memberships", s.serve(s.organisation(lockEmailFirst, s.createMembership)))
	mux.HandleFunc("PATCH "+org+"/memberships/{membershipId}", s.serve(s.organisation(lockOrganisation, s.updateMembership)))
	mux.HandleFunc("GET "+org+"/roles", s.serve(s.organisation(readOnly, s.listRoles)))
	mux.HandleFunc("POST "+org+"/roles", s.serve(s.organisation(lockOrganisation, s.createRole)))
	mux.HandleFunc("PATCH "+org+"/roles/{roleId}", s.serve(s.organisation(lockOrganisation, s.updateRole)))
	mux.HandleFunc("DELETE "+org+"/roles/{roleId}", s.serve(s.organisation(lockOrganisation, s.deleteRole)))
	s.registerWorkRoutes(mux, org)
	s.registerCollaborationRoutes(mux, org)
	return mux, nil
}

func (s *Server) serve(fn endpoint) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			if recover() != nil {
				s.log.ErrorContext(r.Context(), "request panicked", "request_id", requestID(r), "route", r.Pattern)
				p := internalError.with()
				writeJSON(w, p.Status, "application/problem+json", p)
			}
		}()
		out, err := fn(r)
		if err == nil && out.file != nil {
			err = s.stream(w, r, *out.file)
			if err == nil {
				return
			}
		}
		if err == nil {
			if out.location != "" {
				w.Header().Set("Location", out.location)
			}
			if out.body == nil {
				w.WriteHeader(out.status)
			} else {
				writeJSON(w, out.status, "application/json", out.body)
			}
			return
		}

		p := new(problem)
		if !errors.As(err, &p) {
			// Driver errors can contain credentials or request data.
			var postgres *pgconn.PgError
			code := ""
			if errors.As(err, &postgres) {
				code = postgres.Code
			}
			s.log.ErrorContext(r.Context(), "request failed", "request_id", requestID(r),
				"route", r.Pattern, "sqlstate", code)
			p = internalError.with()
		}
		if p.Status == http.StatusUnauthorized {
			w.Header().Set("WWW-Authenticate", "Bearer")
		}
		writeJSON(w, p.Status, "application/problem+json", p)
	}
}

func requestID(r *http.Request) string {
	id := r.Header.Get("X-Request-Id")
	if len(id) != 32 || strings.ContainsFunc(id, func(c rune) bool {
		return !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f')
	}) {
		return ""
	}
	return id
}

func writeJSON(w http.ResponseWriter, status int, mediaType string, value any) {
	w.Header().Set("Content-Type", mediaType)
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func (s *Server) ready(r *http.Request) (response, error) {
	ctx, cancel := context.WithTimeout(r.Context(), time.Second)
	defer cancel()
	if err := s.pool.Ping(ctx); err != nil {
		return response{}, unavailable.with()
	}
	return response{status: http.StatusNoContent}, nil
}

type identity struct {
	userID int64
	digest string
}

func (s *Server) authenticated(fn func(*http.Request, identity) (response, error)) endpoint {
	return func(r *http.Request) (response, error) {
		authorization := r.Header.Values("Authorization")
		if len(authorization) != 1 {
			return response{}, unauthenticated.with()
		}
		scheme, token, _ := strings.Cut(authorization[0], " ")
		if !strings.EqualFold(scheme, "Bearer") || len(token) != 43 {
			return response{}, unauthenticated.with()
		}
		raw, err := base64.RawURLEncoding.Strict().DecodeString(token)
		if err != nil || len(raw) != 32 || token != base64.RawURLEncoding.EncodeToString(raw) {
			return response{}, unauthenticated.with()
		}
		digest := tokenDigest(token)
		userID, err := s.queries.FindActiveToken(r.Context(), digest)
		if errors.Is(err, pgx.ErrNoRows) {
			return response{}, unauthenticated.with()
		}
		if err != nil {
			return response{}, err
		}
		return fn(r, identity{userID, digest})
	}
}

func tokenDigest(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

type scope struct {
	organisationID int64
	userID         int64
	actor          db.ActiveMembershipRow
	queries        *db.Queries
	tx             pgx.Tx
	workWrite      bool
}

func (s scope) has(grant string) bool {
	return slices.Contains(s.actor.Permissions, grant)
}

func (s scope) require(grant string) error {
	if !s.has(grant) {
		return forbidden.with()
	}
	return nil
}

func (s scope) delegate(grants []string) error {
	for _, grant := range grants {
		if err := s.require(grant); err != nil {
			return err
		}
	}
	return nil
}

func (s *scope) refreshActor(ctx context.Context) error {
	actor, err := s.queries.ActiveMembership(ctx, db.ActiveMembershipParams{
		OrganisationID: s.organisationID, UserID: &s.userID,
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return notFound.with()
	}
	s.actor = actor
	return err
}

type directoryAccess uint8

const (
	readOnly directoryAccess = iota
	lockOrganisation
	shareOrganisation
	markRead
	lockEmailFirst
)

var readSnapshot = pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly}

func (s *Server) organisation(access directoryAccess, fn func(*http.Request, scope) (response, error)) endpoint {
	return s.authenticated(func(r *http.Request, id identity) (response, error) {
		return s.inOrganisation(r, id, access, fn)
	})
}

func (s *Server) inOrganisation(r *http.Request, id identity, access directoryAccess, fn func(*http.Request, scope) (response, error)) (response, error) {
	orgID, err := pathID(r, "organisationId")
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	options := pgx.TxOptions{}
	if access == readOnly {
		options = readSnapshot
	}
	var out response
	err = pgx.BeginTxFunc(ctx, s.pool, options, func(tx pgx.Tx) error {
		sc := scope{organisationID: orgID, userID: id.userID, queries: s.queries.WithTx(tx), tx: tx, workWrite: access == shareOrganisation}
		if err := sc.refreshActor(ctx); err != nil {
			return err
		}
		switch access {
		case lockOrganisation:
			if err := sc.lockAndRefresh(ctx); err != nil {
				return err
			}
		case shareOrganisation:
			if _, err := sc.queries.ShareOrganisation(ctx, orgID); err != nil {
				return err
			}
			if err := sc.refreshActor(ctx); err != nil {
				return err
			}
		}
		var err error
		out, err = fn(r, sc)
		return err
	})
	return out, err
}

func (s *scope) lockAndRefresh(ctx context.Context) error {
	if _, err := s.queries.LockOrganisation(ctx, s.organisationID); err != nil {
		return err
	}
	return s.refreshActor(ctx)
}

func (s *Server) transaction(ctx context.Context, options pgx.TxOptions, fn func(*db.Queries) (response, error)) (response, error) {
	var out response
	err := pgx.BeginTxFunc(ctx, s.pool, options, func(tx pgx.Tx) error {
		var err error
		out, err = fn(s.queries.WithTx(tx))
		return err
	})
	return out, err
}
