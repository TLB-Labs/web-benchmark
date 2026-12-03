package api

import (
	"cmp"
	"errors"
	"log/slog"
	"net/http"
	"slices"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

type fieldIssue struct {
	Location string `json:"location"`
	Pointer  string `json:"pointer"`
	Code     string `json:"code"`
	Detail   string `json:"detail"`
}

func issue(location, pointer, code string) fieldIssue {
	return fieldIssue{location, pointer, code, "Check the field against the API contract."}
}

type problem struct {
	Type   string       `json:"type"`
	Title  string       `json:"title"`
	Status int          `json:"status"`
	Detail string       `json:"detail"`
	Errors []fieldIssue `json:"errors,omitempty"`
}

func (p *problem) Error() string { return p.Title }

type problemType struct {
	status              int
	code, title, detail string
}

func (p problemType) error(issues ...fieldIssue) *problem {
	slices.SortFunc(issues, func(a, b fieldIssue) int {
		return cmp.Or(cmp.Compare(a.Location, b.Location), cmp.Compare(a.Code, b.Code), cmp.Compare(a.Pointer, b.Pointer))
	})
	return &problem{
		Type:  "https://tlb-labs.github.io/web-benchmark/problems/" + p.code,
		Title: p.title, Status: p.status, Detail: p.detail, Errors: issues,
	}
}

var (
	malformed            = problemType{400, "malformed_request", "Malformed request", "The request syntax or encoding is invalid."}
	parameters           = problemType{400, "invalid_parameters", "Invalid parameters", "One or more request parameters are invalid."}
	invalidCredentials   = problemType{400, "invalid_credentials", "Invalid credentials", "The email or password is incorrect."}
	unauthenticated      = problemType{401, "unauthenticated", "Unauthenticated", "A valid bearer token is required."}
	forbidden            = problemType{403, "forbidden", "Forbidden", "The action is not permitted."}
	notFound             = problemType{404, "not_found", "Not found", "The requested resource was not found."}
	stale                = problemType{409, "stale_version", "Stale version", "The record version has changed."}
	lifecycle            = problemType{409, "lifecycle_conflict", "Lifecycle conflict", "The record state does not allow this action."}
	budgetExceeded       = problemType{409, "budget_exceeded", "Budget exceeded", "The work exceeds the project budget."}
	scheduleOverlap      = problemType{409, "schedule_overlap", "Schedule overlap", "The schedule overlaps another unfinished task for the assignee."}
	assignmentIneligible = problemType{409, "assignment_ineligible", "Assignment ineligible", "The membership cannot take this assignment."}
	lastAdministrator    = problemType{409, "last_administrator", "Last Administrator", "The organisation must retain an active Administrator."}
	duplicateEmail       = problemType{409, "duplicate_email", "Duplicate email", "The email is already registered."}
	duplicateMembership  = problemType{409, "duplicate_membership", "Duplicate membership", "The email already has a membership in this organisation."}
	duplicateName        = problemType{409, "duplicate_name", "Duplicate name", "The name is already in use."}
	unsupportedMedia     = problemType{415, "unsupported_media_type", "Unsupported media type", "The request or file media type is unsupported."}
	invalidBody          = problemType{422, "validation_failed", "Validation failed", "One or more request fields are invalid."}
	internalError        = problemType{500, "internal_error", "Internal error", "An unexpected error occurred."}
	unavailable          = problemType{503, "service_unavailable", "Service unavailable", "The service is temporarily unavailable."}
)

func writeProblem(c *gin.Context, p *problem) {
	c.Header("Content-Type", "application/problem+json")
	if p.Status == 401 {
		c.Header("WWW-Authenticate", "Bearer")
	}
	c.AbortWithStatusJSON(p.Status, p)
}

func (s *server) fail(c *gin.Context, err error) {
	var p *problem
	if !errors.As(err, &p) {
		var pgError *pgconn.PgError
		var state string
		if errors.As(err, &pgError) {
			state = pgError.SQLState()
		}
		s.log.ErrorContext(c.Request.Context(), "request failed", "route", c.FullPath(),
			"request_id", requestID(c), "sqlstate", state)
		p = internalError.error()
	}
	writeProblem(c, p)
}

func recoverRequests(log *slog.Logger) gin.HandlerFunc {
	return func(c *gin.Context) {
		defer func() {
			if recover() != nil {
				log.ErrorContext(c.Request.Context(), "request panicked", "route", c.FullPath(), "request_id", requestID(c))
				if !c.Writer.Written() {
					writeProblem(c, internalError.error())
				} else {
					panic(http.ErrAbortHandler)
				}
			}
		}()
		c.Next()
	}
}

func visibleRecord(err error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return notFound.error()
	}
	return err
}

func uniqueViolation(err error, kind problemType, constraints ...string) error {
	var pgError *pgconn.PgError
	if errors.As(err, &pgError) && pgError.Code == "23505" && slices.Contains(constraints, pgError.ConstraintName) {
		return kind.error()
	}
	return err
}
