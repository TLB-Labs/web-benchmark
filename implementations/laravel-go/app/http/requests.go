package httpapi

import (
	"context"
	"encoding/json/jsontext"
	json "encoding/json/v2"
	"math"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"go.laravel.com/validation"
	"go.laravel.com/validation/rule"
	"go.laravel.com/web"
)

var (
	jsonMedia = regexp.MustCompile(`(?i)^application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?$`)
	pointer   = strings.NewReplacer("~", "~0", "/", "~1")
)

type jsonBodyKey struct{}

func requireJSON(r *web.Request, next web.Next) *web.Response {
	if !hasJSONMedia(r) {
		return web.Fail(unsupported.with())
	}
	// Use Laravel's strict decoder without the form input adapter's float64
	// conversion. The contract validates numbers from their exact JSON spelling.
	value, err := r.JSON[jsontext.Value]()
	if err != nil {
		return fail(err)
	}
	input, err := object(r, "", value)
	if err != nil {
		return fail(err)
	}
	return next(withJSONBody(r, input))
}

func hasJSONMedia(r *web.Request) bool {
	media := r.Header.Values("Content-Type")
	return len(media) == 1 && jsonMedia.MatchString(media[0])
}

func withJSONBody(r *web.Request, input *body) *web.Request {
	request := r.Request.WithContext(context.WithValue(r, jsonBodyKey{}, input))
	request.Body = http.NoBody
	request.ContentLength = 0
	return r.WithHTTP(request)
}

type body struct {
	ctx     context.Context
	prefix  string
	members map[string]jsontext.Value
	fields  []fieldError
}

func jsonBody(r *web.Request) *body {
	return r.Value(jsonBodyKey{}).(*body)
}

func object(ctx context.Context, prefix string, value jsontext.Value) (*body, error) {
	if value.Kind() != '{' {
		return nil, invalid.with(field("body", prefix, "invalid_type"))
	}
	var members map[string]jsontext.Value
	if err := json.Unmarshal(value, &members); err != nil {
		return nil, malformed.with()
	}
	return &body{ctx: ctx, prefix: prefix, members: members}, nil
}

func (b *body) add(key, code string) {
	b.fields = append(b.fields, field("body", b.prefix+"/"+pointer.Replace(key), code))
}

func (b *body) take(key string, required bool, kind jsontext.Kind) jsontext.Value {
	value, present := b.members[key]
	delete(b.members, key)
	switch {
	case !present && required:
		b.add(key, "required")
	case present && kind != value.Kind():
		b.add(key, "invalid_type")
	case present:
		return value
	}
	return nil
}

func (b *body) nested(key string) *body {
	value := b.take(key, false, '{')
	if value == nil {
		return nil
	}
	child, err := object(b.ctx, b.prefix+"/"+pointer.Replace(key), value)
	if err != nil {
		b.add(key, "invalid_type")
	}
	return child
}

func (b *body) finish() error {
	for key := range b.members {
		b.add(key, "unknown_field")
	}
	if len(b.fields) != 0 {
		return invalid.with(b.fields...)
	}
	return nil
}

func (b *body) requireChange(changed bool) {
	if !changed && len(b.fields) == 0 && len(b.members) == 0 {
		b.fields = append(b.fields, field("body", b.prefix, "invalid_combination"))
	}
}

func (b *body) text(key string, required bool, normalize func(string) string, rules ...validation.Rule) *string {
	raw := b.take(key, required, '"')
	if raw == nil {
		return nil
	}
	var input struct{ Value string }
	if err := json.Unmarshal(raw, &input.Value); err != nil {
		b.add(key, "invalid_type")
		return nil
	}
	if normalize != nil {
		input.Value = normalize(input.Value)
	}
	if len(rules) > 0 {
		errs, err := validation.Validate(b.ctx, &input, rule.Field(&input.Value, append([]validation.Rule{rule.Bail}, rules...)...))
		// All rules here are pure checks and return only validation failures.
		if err != nil {
			panic(err)
		}
		if len(errs) > 0 {
			b.add(key, errs[0].Messages[0])
			return nil
		}
	}
	return &input.Value
}

func trimSpaces(s string) string { return strings.Trim(s, " ") }

func lowerASCII(s string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'A' && r <= 'Z' {
			return r + ('a' - 'A')
		}
		return r
	}, s)
}

func textRule(code string, valid func(string) bool) validation.Rule {
	return rule.Func(func(_ context.Context, field validation.Field) error {
		if !valid(field.String()) {
			return field.Fail(code)
		}
		return nil
	})
}

// Laravel skips ordinary rules on whitespace-only strings. The wire treats
// their length and content separately after applying the prescribed trimming.
type onBlank struct{ validation.Rule }

func (onBlank) Implicit() bool { return true }

func (b *body) name(key string, required bool, maximum int) *string {
	return b.boundedText(key, required, maximum, trimSpaces, false)
}

func (b *body) boundedText(key string, required bool, maximum int, normalise func(string) string, multiline bool) *string {
	return b.text(key, required, normalise,
		onBlank{rule.Between(1, maximum).Message("out_of_range")},
		onBlank{textRule("invalid_format", func(s string) bool {
			hasControl := strings.ContainsFunc(s, func(r rune) bool {
				return unicode.IsControl(r) && !(multiline && (r == '\n' || r == '\t'))
			})
			return !hasControl && strings.ContainsFunc(s, func(r rune) bool { return !unicode.IsSpace(r) })
		})},
	)
}

const emailPattern = "^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"

var emailFormat = rule.Regex(emailPattern).Message("invalid_format")

func (b *body) email() *string {
	return b.emailField(true)
}

func (b *body) emailField(required bool) *string {
	return b.text("email", required, func(s string) string { return lowerASCII(trimSpaces(s)) },
		rule.Max(254).Message("out_of_range"), rule.Required.Message("invalid_format"), emailFormat,
		textRule("invalid_format", func(s string) bool { return strings.IndexByte(s, '@') <= 64 }),
	)
}

type passwordRule struct{}

// Laravel's ordinary rules skip whitespace-only strings. Passwords are
// untrimmed and can consist entirely of whitespace.
func (passwordRule) Implicit() bool { return true }

func (passwordRule) Validate(_ context.Context, field validation.Field) error {
	password := field.String()
	length := utf8.RuneCountInString(password)
	if length < 8 || length > 64 || len(password) > 72 {
		return field.Fail("out_of_range")
	}
	if strings.ContainsRune(password, 0) {
		return field.Fail("invalid_format")
	}
	return nil
}

func (b *body) password() *string {
	return b.text("password", true, nil, passwordRule{})
}

func (b *body) choice(key string, required bool, allowed ...string) *string {
	return b.text(key, required, nil, rule.Required.Message("invalid_value"), rule.In(allowed...).Message("invalid_value"))
}

func (b *body) timeZone(zones map[string]*time.Location, required bool) *string {
	return b.text("timeZone", required, nil,
		rule.Required.Message("invalid_format"),
		rule.Max(64).Message("out_of_range"),
		textRule("invalid_format", func(name string) bool { return zones[name] != nil }),
	)
}

func (b *body) version() int32 {
	value := b.integer("version", true, 1, math.MaxInt32)
	if value == nil {
		return 0
	}
	return *value
}

func (b *body) integer(key string, required bool, minimum, maximum int32) *int32 {
	raw := b.take(key, required, '0')
	if raw == nil {
		return nil
	}
	number, code := integerNumber(string(raw), minimum, maximum)
	if code != "" {
		b.add(key, code)
		return nil
	}
	return &number
}

// JSON Schema integers include equivalent decimal and exponent spellings.
// Work with decimal digits to avoid accepting a fraction rounded by float64.
func integerNumber(raw string, minimum, maximum int32) (int32, string) {
	mantissa, exponent, _ := strings.Cut(strings.ToLower(raw), "e")
	negative := strings.HasPrefix(mantissa, "-")
	whole, fraction, _ := strings.Cut(strings.TrimPrefix(mantissa, "-"), ".")
	digits := strings.TrimLeft(whole+fraction, "0")
	if digits == "" {
		if minimum == 0 {
			return 0, ""
		}
		return 0, "out_of_range"
	}
	var shift int64
	if exponent != "" {
		parsed, err := strconv.ParseInt(exponent, 10, 64)
		if err != nil || parsed > int64(len(raw))+10 || parsed < -int64(len(raw)) {
			if strings.HasPrefix(exponent, "-") {
				return 0, "invalid_type"
			}
			return 0, "out_of_range"
		}
		shift = parsed
	}
	scale := shift - int64(len(fraction))
	if scale < 0 {
		trailing := len(digits) - len(strings.TrimRight(digits, "0"))
		if -scale > int64(trailing) {
			return 0, "invalid_type"
		}
		digits = digits[:int64(len(digits))+scale]
		scale = 0
	}
	if negative || int64(len(digits))+scale > 10 {
		return 0, "out_of_range"
	}
	value, err := strconv.ParseInt(digits+strings.Repeat("0", int(scale)), 10, 32)
	if err != nil || value < int64(minimum) || value > int64(maximum) {
		return 0, "out_of_range"
	}
	return int32(value), ""
}

func (b *body) id(key string, required bool) *int64 {
	raw := b.text(key, required, nil)
	if raw == nil {
		return nil
	}
	value, ok := canonicalNumber(*raw, 1, math.MaxInt64)
	if !ok {
		b.add(key, "invalid_format")
		return nil
	}
	return &value
}

func (b *body) permissions(required bool) []string {
	raw := b.take("permissions", required, '[')
	if raw == nil {
		return nil
	}
	var items []jsontext.Value
	if err := json.Unmarshal(raw, &items); err != nil {
		b.add("permissions", "invalid_type")
		return nil
	}
	catalogue := directory.PermissionNames()
	names := make([]string, 0, len(items))
	for i, item := range items {
		path := b.prefix + "/permissions/" + strconv.Itoa(i)
		var name string
		switch {
		case item.Kind() != '"' || json.Unmarshal(item, &name) != nil:
			b.fields = append(b.fields, field("body", path, "invalid_type"))
		case !slices.Contains(catalogue, name):
			b.fields = append(b.fields, field("body", path, "invalid_value"))
		case slices.Contains(names, name):
			b.fields = append(b.fields, field("body", path, "duplicate"))
		default:
			names = append(names, name)
		}
	}
	return directory.OrderedPermissions(names)
}

func canonicalNumber(raw string, minValue, maxValue int64) (int64, bool) {
	if len(raw) == 0 || (len(raw) > 1 && raw[0] == '0') ||
		strings.ContainsFunc(raw, func(r rune) bool { return r < '0' || r > '9' }) {
		return 0, false
	}
	value, err := strconv.ParseInt(raw, 10, 64)
	return value, err == nil && value >= minValue && value <= maxValue
}

func pathID(r *web.Request, key string) (int64, error) {
	id, ok := canonicalNumber(r.PathValue(key), 1, math.MaxInt64)
	if !ok {
		return 0, parameters.with(field("path", key, "invalid_format"))
	}
	return id, nil
}

type queryRule func(string) string

func queryFields(r *web.Request, allowed map[string]queryRule) (map[string]string, error) {
	values := make(map[string]string)
	var fields []fieldError
	for raw := range strings.SplitSeq(r.URL.RawQuery, "&") {
		if raw == "" && r.URL.RawQuery == "" {
			break
		}
		key, value, _ := strings.Cut(raw, "=")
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
	if len(fields) > 0 {
		return nil, parameters.with(fields...)
	}
	return values, nil
}

func noQuery(r *web.Request, next web.Next) *web.Response {
	if _, err := queryFields(r, nil); err != nil {
		return web.Fail(err)
	}
	return next(r)
}

func queryNumber(minValue, maxValue int64) queryRule {
	return func(raw string) string {
		if raw == "" || (len(raw) > 1 && raw[0] == '0') ||
			strings.ContainsFunc(raw, func(r rune) bool { return r < '0' || r > '9' }) {
			return "invalid_format"
		}
		if _, ok := canonicalNumber(raw, minValue, maxValue); !ok {
			return "out_of_range"
		}
		return ""
	}
}

func pagination(r *web.Request, states bool) (directory.Page, error) {
	checks := make(map[string]queryRule)
	if states {
		checks["state"] = queryChoice("active", "invited", "suspended")
	}
	page, _, err := pageParameters(r, checks)
	return page, err
}

func queryChoice(choices ...string) queryRule {
	return func(raw string) string {
		if !slices.Contains(choices, raw) {
			return "invalid_value"
		}
		return ""
	}
}

func pageParameters(r *web.Request, checks map[string]queryRule) (directory.Page, map[string]string, error) {
	if checks == nil {
		checks = make(map[string]queryRule, 2)
	}
	checks["offset"], checks["limit"] = queryNumber(0, math.MaxInt32), queryNumber(1, 100)
	query, err := queryFields(r, checks)
	page := directory.Page{Limit: 25, State: query["state"]}
	page.Offset, _ = strconv.Atoi(query["offset"])
	if query["limit"] != "" {
		page.Limit, _ = strconv.Atoi(query["limit"])
	}
	return page, query, err
}

func deleteVersion(r *web.Request) (int32, error) {
	query, err := queryFields(r, map[string]queryRule{"version": queryNumber(1, math.MaxInt32)})
	if err != nil {
		return 0, err
	}
	if query["version"] == "" {
		return 0, parameters.with(field("query", "version", "required"))
	}
	version, _ := strconv.ParseInt(query["version"], 10, 32)
	return int32(version), nil
}
