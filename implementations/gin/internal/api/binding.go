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

	"github.com/gin-gonic/gin"
	"github.com/gin-gonic/gin/binding"
	"github.com/go-playground/validator/v10"
)

// contractJSON is a Gin binding with a strict lexical pass. For example,
// the standard JSON binder accepts repeated keys and replaces lone surrogates.
type contractJSON struct{}

var jsonMedia = regexp.MustCompile(`(?i)^application/json(?:[ 	]*;[ 	]*charset[ 	]*=[ 	]*(?:utf-8|"utf-8"))?$`)

func (contractJSON) Name() string { return "contract JSON" }

func (contractJSON) Bind(r *http.Request, destination any) error {
	if !hasJSONMedia(r) {
		return unsupportedMedia.error()
	}
	raw, err := readJSONValue(r.Body)
	if err != nil {
		return err
	}
	return destination.(bodyInput).decode(raw)
}

func hasJSONMedia(r *http.Request) bool {
	contentType := r.Header.Values("Content-Type")
	return len(contentType) == 1 &&
		!strings.ContainsFunc(contentType[0], func(r rune) bool { return r > unicode.MaxASCII }) &&
		jsonMedia.MatchString(contentType[0])
}

func readJSONValue(body io.Reader) ([]byte, error) {
	decoder := jsontext.NewDecoder(body)
	value, err := decoder.ReadValue()
	if err != nil {
		return nil, malformed.error()
	}
	// ReadValue returns a view into the decoder buffer, valid until the next read.
	raw := bytes.Clone(value)
	if _, err := decoder.ReadValue(); !errors.Is(err, io.EOF) {
		return nil, malformed.error()
	}
	return raw, nil
}

type bodyInput interface {
	decode([]byte) error
}

type bindFields func(*object)

func (f bindFields) decode(raw []byte) error {
	if raw[0] != '{' {
		return invalidBody.error(issue("body", "", "invalid_type"))
	}
	var fields []fieldIssue
	obj := newObject(raw, "", &fields)
	f(obj)
	obj.rejectUnknown()
	if len(fields) != 0 {
		return invalidBody.error(fields...)
	}
	return nil
}

func bindJSON(c *gin.Context, read bindFields) error {
	return bindContract(c, read, contractJSON{})
}

func bindContract(c *gin.Context, read bindFields, binder binding.Binding) error {
	// Bound direct requests too. nginx applies the same envelope before proxying.
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, 10_065_536)
	return c.ShouldBindWith(read, binder)
}

type object struct {
	fields map[string]json.RawMessage
	path   string
	issues *[]fieldIssue
}

func newObject(raw []byte, path string, issues *[]fieldIssue) *object {
	obj := &object{path: path, issues: issues}
	// The lexical pass has already accepted the complete JSON value.
	_ = json.Unmarshal(raw, &obj.fields)
	return obj
}

var pointerEscaper = strings.NewReplacer("~", "~0", "/", "~1")

func (o *object) reject(key, code string) {
	*o.issues = append(*o.issues, issue("body", o.path+"/"+pointerEscaper.Replace(key), code))
}

func (o *object) field(key string, required bool) json.RawMessage {
	raw := o.fields[key]
	delete(o.fields, key)
	if required && raw == nil {
		o.reject(key, "required")
	}
	return raw
}

func (o *object) rejectUnknown() {
	for key := range o.fields {
		o.reject(key, "unknown_field")
	}
}

func (o *object) nested(key string, read bindFields) {
	raw := o.field(key, false)
	if raw == nil {
		return
	}
	if raw[0] != '{' {
		o.reject(key, "invalid_type")
		return
	}
	child := newObject(raw, o.path+"/"+pointerEscaper.Replace(key), o.issues)
	read(child)
	child.rejectUnknown()
}

type textRule func(string) (string, string)

func (o *object) text(key string, required bool, rule textRule) *string {
	raw := o.field(key, required)
	if raw == nil {
		return nil
	}
	var value string
	if raw[0] != '"' || json.Unmarshal(raw, &value) != nil {
		o.reject(key, "invalid_type")
		return nil
	}
	value, code := rule(value)
	if code != "" {
		o.reject(key, code)
		return nil
	}
	return &value
}

func (o *object) version() int32 {
	raw := o.field("version", true)
	if raw == nil {
		return 0
	}
	value := string(raw)
	if !integerJSON.MatchString(value) {
		o.reject("version", "invalid_type")
		return 0
	}
	number, err := strconv.ParseInt(value, 10, 32)
	if err != nil || number <= 0 {
		o.reject("version", "out_of_range")
		return 0
	}
	return int32(number)
}

func (o *object) id(key string, required bool) *int64 {
	var id int64
	if o.text(key, required, func(value string) (string, string) {
		var valid bool
		id, valid = parseID(value)
		if !valid {
			return value, "invalid_format"
		}
		return value, ""
	}) == nil {
		return nil
	}
	return &id
}

func (o *object) requireChange(hasField bool) {
	if !hasField && len(o.fields) == 0 && len(*o.issues) == 0 {
		*o.issues = append(*o.issues, issue("body", o.path, "invalid_combination"))
	}
}

func (o *object) permissions(required bool) []string {
	raw := o.field("permissions", required)
	if raw == nil {
		return nil
	}
	var entries []json.RawMessage
	if raw[0] != '[' || json.Unmarshal(raw, &entries) != nil {
		o.reject("permissions", "invalid_type")
		return nil
	}
	seen := make(map[string]bool, len(permissionCatalogue))
	for i, entry := range entries {
		var permission, code string
		switch {
		case entry[0] != '"' || json.Unmarshal(entry, &permission) != nil:
			code = "invalid_type"
		case !slices.Contains(permissionCatalogue, permission):
			code = "invalid_value"
		case seen[permission]:
			code = "duplicate"
		default:
			seen[permission] = true
		}
		if code != "" {
			*o.issues = append(*o.issues, issue("body", o.path+"/permissions/"+strconv.Itoa(i), code))
		}
	}

	ordered := make([]string, 0, len(seen))
	for _, permission := range permissionCatalogue {
		if seen[permission] {
			ordered = append(ordered, permission)
		}
	}
	return ordered
}

func nameRule(length int) textRule {
	limits := "min=1,max=" + strconv.Itoa(length)
	return func(value string) (string, string) {
		value = strings.Trim(value, " ")
		if binding.Validator.Engine().(*validator.Validate).Var(value, limits) != nil {
			return value, "out_of_range"
		}
		if strings.ContainsFunc(value, unicode.IsControl) || strings.TrimSpace(value) == "" {
			return value, "invalid_format"
		}
		return value, ""
	}
}

var name = nameRule(120)
var roleName = nameRule(80)
var addressPattern = regexp.MustCompile("^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

func email(value string) (string, string) {
	address := []byte(strings.Trim(value, " "))
	for i, b := range address {
		if b >= 'A' && b <= 'Z' {
			address[i] = b + ('a' - 'A')
		}
	}
	value = string(address)
	switch {
	case utf8.RuneCount(address) > 254:
		return value, "out_of_range"
	case bytes.IndexByte(address, '@') > 64 || !addressPattern.Match(address):
		return value, "invalid_format"
	default:
		return value, ""
	}
}

func password(value string) (string, string) {
	if len(value) > 72 || binding.Validator.Engine().(*validator.Validate).Var(value, "min=8,max=64") != nil {
		return value, "out_of_range"
	}
	if strings.IndexByte(value, 0) >= 0 {
		return value, "invalid_format"
	}
	return value, ""
}

func oneOf(values ...string) textRule {
	return func(value string) (string, string) {
		if !slices.Contains(values, value) {
			return value, "invalid_value"
		}
		return value, ""
	}
}

var zonePattern = regexp.MustCompile(`^[A-Za-z0-9_.+-]+(/[A-Za-z0-9_.+-]+)*$`)

func (s *server) timeZone(value string) (string, string) {
	switch {
	case utf8.RuneCountInString(value) > 64:
		return value, "out_of_range"
	case !zonePattern.MatchString(value):
		return value, "invalid_format"
	case !s.zones[value]:
		return value, "invalid_value"
	default:
		return value, ""
	}
}

var integerJSON = regexp.MustCompile(`^-?(0|[1-9][0-9]*)$`)
var unsigned = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)

func parseID(value string) (int64, bool) {
	n, err := strconv.ParseInt(value, 10, 64)
	return n, err == nil && n > 0 && unsigned.MatchString(value)
}

func pathID(c *gin.Context, key string) (int64, error) {
	value, err := url.PathUnescape(c.Param(key))
	if id, ok := parseID(value); err == nil && ok {
		return id, nil
	}
	return 0, parameters.error(issue("path", key, "invalid_format"))
}

type queryRule func(string) string

func validateQuery(c *gin.Context, allowed map[string]queryRule, required ...string) (url.Values, error) {
	return validateRawQuery(c.Request.URL, allowed, required...)
}

func validateRawQuery(requestURL *url.URL, allowed map[string]queryRule, required ...string) (url.Values, error) {
	values := make(url.Values)
	var issues []fieldIssue
	for part := range strings.SplitSeq(requestURL.RawQuery, "&") {
		if part == "" {
			continue
		}
		rawKey, rawValue, _ := strings.Cut(part, "=")
		key, keyErr := url.QueryUnescape(rawKey)
		value, valueErr := url.QueryUnescape(rawValue)
		if keyErr != nil || valueErr != nil || !utf8.ValidString(key) || !utf8.ValidString(value) {
			return nil, malformed.error()
		}
		var code string
		rule, known := allowed[key]
		switch {
		case values.Has(key):
			code = "duplicate"
		case !known:
			code = "unknown_field"
		default:
			code = rule(value)
		}
		values.Add(key, value)
		if code != "" {
			issues = append(issues, issue("query", key, code))
		}
	}
	for _, key := range required {
		if !values.Has(key) {
			issues = append(issues, issue("query", key, "required"))
		}
	}
	if len(issues) > 0 {
		return nil, parameters.error(issues...)
	}
	return values, nil
}

func queryNumber(minimum, maximum int64) queryRule {
	return func(value string) string {
		if !unsigned.MatchString(value) {
			return "invalid_format"
		}
		n, err := strconv.ParseInt(value, 10, 32)
		if err != nil || n < minimum || n > maximum {
			return "out_of_range"
		}
		return ""
	}
}

type pagination struct {
	Offset int32 `json:"offset"`
	Limit  int32 `json:"limit"`
}

func paginationRules() map[string]queryRule {
	return map[string]queryRule{"offset": queryNumber(0, math.MaxInt32), "limit": queryNumber(1, 100)}
}

func readPagination(query url.Values) pagination {
	page := pagination{Limit: 25}
	if query.Has("limit") {
		n, _ := strconv.ParseInt(query.Get("limit"), 10, 32)
		page.Limit = int32(n)
	}
	offset, _ := strconv.ParseInt(query.Get("offset"), 10, 32)
	page.Offset = int32(offset)
	return page
}

func pageQuery(c *gin.Context, filterMemberships bool) (pagination, string, error) {
	rules := paginationRules()
	if filterMemberships {
		rules["state"] = queryEnum("active", "invited", "suspended")
	}
	query, err := validateQuery(c, rules)
	if err != nil {
		return pagination{}, "", err
	}
	return readPagination(query), query.Get("state"), nil
}

func versionQuery(c *gin.Context) (int32, error) {
	query, err := validateQuery(c, map[string]queryRule{"version": queryNumber(1, math.MaxInt32)}, "version")
	if err != nil {
		return 0, err
	}
	version, _ := strconv.ParseInt(query.Get("version"), 10, 32)
	return int32(version), nil
}

func noQuery(c *gin.Context) error {
	_, err := validateQuery(c, nil)
	return err
}
