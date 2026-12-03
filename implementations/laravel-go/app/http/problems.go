package httpapi

import (
	"cmp"
	"errors"
	"net/http"
	"slices"
	"strings"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/reports"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/web"
)

type fieldError struct {
	Location string `json:"location"`
	Pointer  string `json:"pointer"`
	Code     string `json:"code"`
	Detail   string `json:"detail"`
}

func field(location, pointer, code string) fieldError {
	return fieldError{location, pointer, code, strings.ReplaceAll(code, "_", " ") + "."}
}

type problemKind struct {
	status int
	code   string
	title  string
	detail string
}

type problem struct {
	Type   string       `json:"type"`
	Title  string       `json:"title"`
	Status int          `json:"status"`
	Detail string       `json:"detail"`
	Errors []fieldError `json:"errors,omitempty"`
}

func (p *problem) Error() string   { return p.Title }
func (p *problem) StatusCode() int { return p.Status }

func (k problemKind) with(fields ...fieldError) *problem {
	slices.SortFunc(fields, func(a, b fieldError) int {
		return cmp.Or(strings.Compare(a.Location, b.Location), strings.Compare(a.Code, b.Code), strings.Compare(a.Pointer, b.Pointer))
	})
	return &problem{"https://tlb-labs.github.io/web-benchmark/problems/" + k.code, k.title, k.status, k.detail, fields}
}

var (
	malformed       = problemKind{400, "malformed_request", "Malformed request", "The request syntax or encoding is invalid."}
	parameters      = problemKind{400, "invalid_parameters", "Invalid parameters", "One or more request parameters are invalid."}
	badCredentials  = problemKind{400, "invalid_credentials", "Invalid credentials", "The email or password is incorrect."}
	unauthenticated = problemKind{401, "unauthenticated", "Unauthenticated", "A valid bearer token is required."}
	forbidden       = problemKind{403, "forbidden", "Forbidden", "The action is not permitted."}
	notFound        = problemKind{404, "not_found", "Not found", "The requested resource was not found."}
	unsupported     = problemKind{415, "unsupported_media_type", "Unsupported media type", "The request or file media type is unsupported."}
	invalid         = problemKind{422, "validation_failed", "Validation failed", "One or more request fields are invalid."}
	internal        = problemKind{500, "internal_error", "Internal error", "An unexpected error occurred."}
	unavailable     = problemKind{503, "service_unavailable", "Service unavailable", "The service is temporarily unavailable."}
)

var commandProblems = map[error]problemKind{
	reports.ErrConflict:              {409, "idempotency_key_conflict", "Idempotency key conflict", "The key was used for different report criteria."},
	directory.ErrDuplicateEmail:      {409, "duplicate_email", "Duplicate email", "A user with this email is already registered."},
	directory.ErrDuplicateName:       {409, "duplicate_name", "Duplicate name", "A role with this name already exists."},
	directory.ErrDuplicateMembership: {409, "duplicate_membership", "Duplicate membership", "The organisation already has a membership or invitation for this email."},
	directory.ErrLastAdministrator:   {409, "last_administrator", "Last Administrator", "The organisation must retain an active Administrator."},
	directory.ErrStaleVersion:        {409, "stale_version", "Stale version", "Read the current version before retrying."},
	directory.ErrLifecycle:           {409, "lifecycle_conflict", "Lifecycle conflict", "The action is incompatible with the current lifecycle."},
	work.ErrAssignment:               {409, "assignment_ineligible", "Assignment ineligible", "The membership is ineligible for this assignment."},
	work.ErrBudget:                   {409, "budget_exceeded", "Budget exceeded", "The change would exceed the project budget."},
	work.ErrOverlap:                  {409, "schedule_overlap", "Schedule overlap", "The schedule overlaps another unfinished task for this assignee."},
}

func RenderProblem(_ *web.Request, err error) *web.Response {
	p := asProblem(err)
	response := web.JSON(p).WithStatus(p.Status).WithHeader("Content-Type", "application/problem+json")
	if p.Status == http.StatusUnauthorized {
		response.WithHeader("WWW-Authenticate", "Bearer")
	}
	return response
}

func asProblem(err error) *problem {
	if p, ok := errors.AsType[*problem](err); ok {
		return p
	}
	for kind, p := range commandProblems {
		if errors.Is(err, kind) {
			return p.with()
		}
	}
	switch {
	case errors.Is(err, directory.ErrOrganisationNeeded):
		return invalid.with(field("body", "/organisation", "required"))
	case errors.Is(err, directory.ErrOrganisationInvited):
		return invalid.with(field("body", "/organisation", "invalid_combination"))
	}
	switch web.StatusOf(err) {
	case 400:
		return malformed.with()
	case 401:
		return unauthenticated.with()
	case 403:
		return forbidden.with()
	case 404, 405:
		return notFound.with()
	case 413:
		return (problemKind{413, "nginx_payload_too_large", "Payload too large", "The request body exceeds the ingress limit."}).with()
	case 415:
		return unsupported.with()
	case 503:
		return unavailable.with()
	default:
		return internal.with()
	}
}

// Translate expected command conflicts before the framework reports faults.
func fail(err error) *web.Response {
	p := asProblem(err)
	if p.Status < 500 {
		return web.Fail(p)
	}
	return web.Fail(err)
}
