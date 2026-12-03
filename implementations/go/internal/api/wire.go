package api

import (
	"bytes"
	"encoding/json"
	"encoding/json/jsontext"
	"errors"
	"io"
	"math"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/go-playground/validator/v10"
)

type fieldError struct {
	Location string `json:"location"`
	Pointer  string `json:"pointer"`
	Code     string `json:"code"`
	Detail   string `json:"detail"`
}

func field(location, pointer, code string) fieldError {
	return fieldError{location, pointer, code, strings.ReplaceAll(code, "_", " ")}
}

type problem struct {
	Type   string       `json:"type"`
	Title  string       `json:"title"`
	Status int          `json:"status"`
	Detail string       `json:"detail"`
	Errors []fieldError `json:"errors,omitempty"`
}

func (p *problem) Error() string { return p.Title }

type problemKind struct {
	status int
	code   string
	title  string
	detail string
}

func (k problemKind) with(fields ...fieldError) *problem {
	slices.SortFunc(fields, func(a, b fieldError) int {
		if order := strings.Compare(a.Location, b.Location); order != 0 {
			return order
		}
		if order := strings.Compare(a.Code, b.Code); order != 0 {
			return order
		}
		return strings.Compare(a.Pointer, b.Pointer)
	})
	return &problem{"https://tlb-labs.github.io/web-benchmark/problems/" + k.code, k.title, k.status, k.detail, fields}
}

var (
	malformed            = problemKind{400, "malformed_request", "Malformed request", "The request syntax or encoding is invalid."}
	parameters           = problemKind{400, "invalid_parameters", "Invalid parameters", "One or more request parameters are invalid."}
	credentials          = problemKind{400, "invalid_credentials", "Invalid credentials", "The email or password is incorrect."}
	unauthenticated      = problemKind{401, "unauthenticated", "Unauthenticated", "A valid bearer token is required."}
	forbidden            = problemKind{403, "forbidden", "Forbidden", "The action is not permitted."}
	notFound             = problemKind{404, "not_found", "Not found", "The requested resource was not found."}
	stale                = problemKind{409, "stale_version", "Stale version", "The record version has changed."}
	budgetExceeded       = problemKind{409, "budget_exceeded", "Budget exceeded", "The change exceeds the project budget."}
	scheduleOverlap      = problemKind{409, "schedule_overlap", "Schedule overlap", "The schedule overlaps an unfinished task assigned to this membership."}
	assignmentIneligible = problemKind{409, "assignment_ineligible", "Assignment ineligible", "The membership is not eligible for this assignment."}
	lifecycle            = problemKind{409, "lifecycle_conflict", "Lifecycle conflict", "The record state does not allow this action."}
	duplicateEmail       = problemKind{409, "duplicate_email", "Duplicate email", "The email is already registered."}
	duplicateName        = problemKind{409, "duplicate_name", "Duplicate name", "The name is already in use."}
	duplicateMembership  = problemKind{409, "duplicate_membership", "Duplicate membership", "The email already has a membership in this organisation."}
	lastAdministrator    = problemKind{409, "last_administrator", "Last Administrator", "The organisation must retain an active Administrator."}
	unsupportedMedia     = problemKind{415, "unsupported_media_type", "Unsupported media type", "The request or file media type is unsupported."}
	validation           = problemKind{422, "validation_failed", "Validation failed", "One or more request fields are invalid."}
	internalError        = problemKind{500, "internal_error", "Internal error", "An unexpected error occurred."}
	unavailable          = problemKind{503, "service_unavailable", "Service unavailable", "The service is temporarily unavailable."}
)

type body struct {
	prefix string
	values map[string]json.RawMessage
	fields []fieldError
}

var jsonMediaType = regexp.MustCompile(`(?i)^application/json(?:[ 	]*;[ 	]*charset[ 	]*=[ 	]*(?:utf-8|"utf-8"))?$`)

func hasJSONMediaType(r *http.Request) bool {
	contentTypes := r.Header.Values("Content-Type")
	return len(contentTypes) == 1 && jsonMediaType.MatchString(contentTypes[0])
}

func readBody(r *http.Request) (*body, error) {
	if !hasJSONMediaType(r) {
		return nil, unsupportedMedia.with()
	}
	return decodeBody(r)
}

func decodeBody(r *http.Request) (*body, error) {
	// The common ingress limit already covers the largest valid API request.
	decoder := jsontext.NewDecoder(io.LimitReader(r.Body, 10_065_537))
	value, err := decoder.ReadValue()
	if err != nil {
		return nil, malformed.with()
	}
	object, isObject := decodeObject(value)
	if _, err := decoder.ReadValue(); !errors.Is(err, io.EOF) {
		return nil, malformed.with()
	}
	if !isObject {
		return nil, validation.with(field("body", "", "invalid_type"))
	}
	return object, nil
}

func decodeObject(value []byte) (*body, bool) {
	if len(value) == 0 || value[0] != '{' {
		return nil, false
	}
	var values map[string]json.RawMessage
	if err := json.Unmarshal(value, &values); err != nil {
		return nil, false
	}
	return &body{values: values}, true
}

var pointerEscape = strings.NewReplacer("~", "~0", "/", "~1")

func (b *body) reject(key, code string) {
	b.fields = append(b.fields, field("body", b.prefix+"/"+pointerEscape.Replace(key), code))
}

func (b *body) take(key string, required bool) json.RawMessage {
	value, ok := b.values[key]
	delete(b.values, key)
	if !ok && required {
		b.reject(key, "required")
	}
	return value
}

func (b *body) string(key string, required bool, check func(string) (string, string)) *string {
	value := b.take(key, required)
	if value == nil {
		return nil
	}
	if value[0] != '"' {
		b.reject(key, "invalid_type")
		return nil
	}
	var decoded string
	if err := json.Unmarshal(value, &decoded); err != nil {
		b.reject(key, "invalid_type")
		return nil
	}
	normalized, code := check(decoded)
	if code != "" {
		b.reject(key, code)
		return nil
	}
	return &normalized
}

func (b *body) object(key string) *body {
	value := b.take(key, false)
	if value == nil {
		return nil
	}
	nested, ok := decodeObject(value)
	if !ok {
		b.reject(key, "invalid_type")
		return nil
	}
	nested.prefix = b.prefix + "/" + pointerEscape.Replace(key)
	return nested
}

func (b *body) collect() []fieldError {
	for key := range b.values {
		b.reject(key, "unknown_field")
	}
	return b.fields
}

func (b *body) finish() error {
	if fields := b.collect(); len(fields) > 0 {
		return validation.with(fields...)
	}
	return nil
}

func (b *body) patchHasChange(present bool) {
	if !present && len(b.fields) == 0 && len(b.values) == 0 {
		b.fields = append(b.fields, field("body", b.prefix, "invalid_combination"))
	}
}

func (b *body) integer(key string, required bool, minimum, maximum int32) *int32 {
	raw := b.take(key, required)
	if raw == nil {
		return nil
	}
	if (raw[0] != '-' && (raw[0] < '0' || raw[0] > '9')) || bytes.ContainsAny(raw, ".eE") {
		b.reject(key, "invalid_type")
		return nil
	}
	value, err := strconv.ParseInt(string(raw), 10, 32)
	if err != nil || value < int64(minimum) || value > int64(maximum) {
		b.reject(key, "out_of_range")
		return nil
	}
	return new(int32(value))
}

func (b *body) version() int32 {
	if version := b.integer("version", true, 1, math.MaxInt32); version != nil {
		return *version
	}
	return 0
}

func (b *body) id(key string, required bool) *int64 {
	value := b.string(key, required, func(s string) (string, string) {
		if _, valid := parseID(s); !valid {
			return s, "invalid_format"
		}
		return s, ""
	})
	if value == nil {
		return nil
	}
	id, _ := parseID(*value)
	return &id
}

var validate = validator.New(validator.WithRequiredStructEnabled())

func name(maximum int) func(string) (string, string) {
	rule := "min=1,max=" + strconv.Itoa(maximum)
	return func(value string) (string, string) {
		value = strings.Trim(value, " ")
		if validate.Var(value, rule) != nil {
			return value, "out_of_range"
		}
		if strings.ContainsFunc(value, unicode.IsControl) ||
			!strings.ContainsFunc(value, func(r rune) bool { return !unicode.IsSpace(r) }) {
			return value, "invalid_format"
		}
		return value, ""
	}
}

var emailPattern = regexp.MustCompile("^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

var asciiLower = strings.NewReplacer("A", "a", "B", "b", "C", "c", "D", "d", "E", "e", "F", "f",
	"G", "g", "H", "h", "I", "i", "J", "j", "K", "k", "L", "l", "M", "m", "N", "n",
	"O", "o", "P", "p", "Q", "q", "R", "r", "S", "s", "T", "t", "U", "u", "V", "v",
	"W", "w", "X", "x", "Y", "y", "Z", "z")

func email(value string) (string, string) {
	value = asciiLower.Replace(strings.Trim(value, " "))
	if len(value) > 254 {
		return value, "out_of_range"
	}
	if strings.IndexByte(value, '@') > 64 || !emailPattern.MatchString(value) {
		return value, "invalid_format"
	}
	return value, ""
}

func password(value string) (string, string) {
	if len(value) > 72 || validate.Var(value, "min=8,max=64") != nil {
		return value, "out_of_range"
	}
	if strings.ContainsRune(value, 0) {
		return value, "invalid_format"
	}
	return value, ""
}

func enum(allowed ...string) func(string) (string, string) {
	return func(value string) (string, string) {
		if !slices.Contains(allowed, value) {
			return value, "invalid_value"
		}
		return value, ""
	}
}

var timeZoneShape = regexp.MustCompile(`^[A-Za-z0-9_+.-]+(/[A-Za-z0-9_+.-]+)*$`)

func (s *Server) timeZone(value string) (string, string) {
	if len(value) > 64 {
		return value, "out_of_range"
	}
	if !timeZoneShape.MatchString(value) {
		return value, "invalid_format"
	}
	if !s.timeZones[value] {
		return value, "invalid_value"
	}
	return value, ""
}

var unsignedDecimal = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)

func parseID(value string) (int64, bool) {
	id, err := strconv.ParseInt(value, 10, 64)
	return id, err == nil && id > 0 && unsignedDecimal.MatchString(value)
}

func pathID(r *http.Request, key string) (int64, error) {
	if id, valid := parseID(r.PathValue(key)); valid {
		return id, nil
	}
	return 0, parameters.with(field("path", key, "invalid_format"))
}

type queryCheck func(string) string

func query(r *http.Request, allowed map[string]queryCheck, required ...string) (map[string]string, error) {
	values := make(map[string]string)
	var fields []fieldError
	if r.URL.RawQuery != "" {
		for _, part := range strings.Split(r.URL.RawQuery, "&") {
			key, value, _ := strings.Cut(part, "=")
			key, keyErr := url.PathUnescape(key)
			value, valueErr := url.QueryUnescape(value)
			if keyErr != nil || valueErr != nil || !utf8.ValidString(key) || !utf8.ValidString(value) {
				return nil, malformed.with()
			}
			check, known := allowed[key]
			_, repeated := values[key]
			switch {
			case repeated:
				fields = append(fields, field("query", key, "duplicate"))
			case !known:
				fields = append(fields, field("query", key, "unknown_field"))
			default:
				if code := check(value); code != "" {
					fields = append(fields, field("query", key, code))
				}
			}
			values[key] = value
		}
	}
	for _, key := range required {
		if _, present := values[key]; !present {
			fields = append(fields, field("query", key, "required"))
		}
	}
	if len(fields) != 0 {
		return nil, parameters.with(fields...)
	}
	return values, nil
}

func queryInteger(minimum, maximum int32) queryCheck {
	return func(value string) string {
		if !unsignedDecimal.MatchString(value) {
			return "invalid_format"
		}
		parsed, err := strconv.ParseInt(value, 10, 32)
		if err != nil || parsed < int64(minimum) || parsed > int64(maximum) {
			return "out_of_range"
		}
		return ""
	}
}

type paging struct {
	offset int32
	limit  int32
	state  string
}

func deleteVersion(r *http.Request) (int32, error) {
	values, err := query(r, map[string]queryCheck{"version": queryInteger(1, math.MaxInt32)}, "version")
	if err != nil {
		return 0, err
	}
	version, _ := strconv.ParseInt(values["version"], 10, 32)
	return int32(version), nil
}

func pagingFields() map[string]queryCheck {
	return map[string]queryCheck{"offset": queryInteger(0, math.MaxInt32), "limit": queryInteger(1, 100)}
}

func readPaging(r *http.Request, memberships bool) (paging, error) {
	allowed := pagingFields()
	if memberships {
		allowed["state"] = func(value string) string {
			_, code := enum("active", "invited", "suspended")(value)
			return code
		}
	}
	values, err := query(r, allowed)
	if err != nil {
		return paging{}, err
	}
	return pageParameters(values), nil
}

func pageParameters(values map[string]string) paging {
	offset, _ := strconv.ParseInt(values["offset"], 10, 32)
	limit, _ := strconv.ParseInt(values["limit"], 10, 32)
	if limit == 0 {
		limit = 25
	}
	return paging{int32(offset), int32(limit), values["state"]}
}
