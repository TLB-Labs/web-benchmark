package api

import (
	"bytes"
	"encoding/json"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/jackc/pgx/v5/pgtype"
)

const (
	maxBudget  = 1_000_000_000_000
	maxRate    = 1_000_000_000
	maxMinutes = 525_600
)

var (
	archiveStates   = []string{"active", "archived"}
	workOrderStates = []string{"draft", "approved", "in_progress", "completed", "closed", "cancelled"}
	workPriorities  = []string{"low", "normal", "high", "urgent"}
	orderActions    = []string{"approve", "complete", "sign_off", "refuse_sign_off", "cancel"}
	taskActions     = []string{"start", "block", "unblock", "finish", "cancel"}

	lineEndings     = strings.NewReplacer("\r\n", "\n", "\r", "\n")
	phonePattern    = regexp.MustCompile(`^\+[1-9][0-9]{1,14}$`)
	datePattern     = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}$`)
	schedulePattern = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](\.[0-9]{1,3})?(Z|[+-](0[0-9]|1[0-9]|2[0-3]):[0-5][0-9])$`)
	likeEscapes     = strings.NewReplacer(`\`, `\\`, "%", `\%`, "_", `\_`)
)

func multiline(maximum int) func(string) (string, string) {
	return func(value string) (string, string) {
		value = lineEndings.Replace(value)
		if length := utf8.RuneCountInString(value); length < 1 || length > maximum {
			return value, "out_of_range"
		}
		if strings.ContainsFunc(value, func(r rune) bool { return unicode.IsControl(r) && r != '\n' && r != '\t' }) ||
			!strings.ContainsFunc(value, func(r rune) bool { return !unicode.IsSpace(r) }) {
			return value, "invalid_format"
		}
		return value, ""
	}
}

func phone(value string) (string, string) {
	if !phonePattern.MatchString(value) {
		return value, "invalid_format"
	}
	return value, ""
}

func (b *body) has(key string) bool {
	_, present := b.values[key]
	return present
}

func (b *body) nullableString(key string, check func(string) (string, string), previous *string) *string {
	if !b.has(key) {
		return previous
	}
	if bytes.Equal(b.values[key], []byte("null")) {
		b.take(key, false)
		return nil
	}
	return b.string(key, false, check)
}

func (b *body) amount(key string, required bool, maximum int64) *int64 {
	value := b.string(key, required, func(s string) (string, string) {
		if !unsignedDecimal.MatchString(s) {
			return s, "invalid_format"
		}
		n, err := strconv.ParseInt(s, 10, 64)
		if err != nil || n > maximum {
			return s, "out_of_range"
		}
		return s, ""
	})
	if value == nil {
		return nil
	}
	n, _ := strconv.ParseInt(*value, 10, 64)
	return &n
}

func calendarDate(value string) (string, string) {
	date, err := time.Parse(time.DateOnly, value)
	if err != nil || !datePattern.MatchString(value) || date.Year() < 1 {
		return value, "invalid_format"
	}
	return value, ""
}

func (b *body) date(key string) pgtype.Date {
	if !b.has(key) || string(b.values[key]) == "null" {
		b.take(key, false)
		return pgtype.Date{}
	}
	return dateValue(b.string(key, false, calendarDate))
}

func dateValue(value *string) pgtype.Date {
	if value == nil {
		return pgtype.Date{}
	}
	date, _ := time.Parse(time.DateOnly, *value)
	return pgtype.Date{Time: date, Valid: true}
}

func (b *body) scheduleTime(key string, previous pgtype.Timestamptz) pgtype.Timestamptz {
	var result pgtype.Timestamptz
	b.nullableString(key, func(value string) (string, string) {
		t, err := time.Parse(time.RFC3339Nano, value)
		if err != nil || !schedulePattern.MatchString(value) || value[:4] == "0000" ||
			strings.HasSuffix(value, "-00:00") {
			return value, "invalid_format"
		}
		utc := t.UTC()
		if utc.Year() < 1 || utc.Year() > 9999 {
			return value, "out_of_range"
		}
		if previous.Valid && previous.Time.Equal(utc) {
			result = previous
		} else {
			result = pgtype.Timestamptz{Time: utc, Valid: true}
		}
		return value, ""
	}, nil)
	return result
}

func (b *body) taskIDs() []int64 {
	raw := b.take("taskIds", true)
	if raw == nil {
		return nil
	}
	if raw[0] != '[' {
		b.reject("taskIds", "invalid_type")
		return nil
	}
	var entries []json.RawMessage
	if err := json.Unmarshal(raw, &entries); err != nil {
		b.reject("taskIds", "invalid_type")
		return nil
	}
	if len(entries) == 0 {
		b.reject("taskIds", "out_of_range")
		return nil
	}
	ids := make([]int64, 0, len(entries))
	seen := make(map[int64]int)
	for i, raw := range entries {
		index := strconv.Itoa(i)
		item := body{prefix: "/taskIds", values: map[string]json.RawMessage{index: raw}}
		if id := item.id(index, true); id != nil {
			if first, duplicate := seen[*id]; duplicate {
				if first >= 0 {
					item.reject(strconv.Itoa(first), "duplicate")
					seen[*id] = -1
				}
				item.reject(index, "duplicate")
			} else {
				seen[*id] = i
			}
			ids = append(ids, *id)
		}
		b.fields = append(b.fields, item.fields...)
	}
	return ids
}

// A declared action selects its permission before media or other field validation.
func transitionBody(r *http.Request, actions []string, authorize func(string) error) (*body, string, int32, error) {
	b, err := decodeBody(r)
	if err == nil {
		var action string
		if json.Unmarshal(b.values["action"], &action) == nil && slices.Contains(actions, action) {
			if err := authorize(action); err != nil {
				return nil, "", 0, err
			}
		}
	}
	if _, err := query(r, nil); err != nil {
		return nil, "", 0, err
	}
	if !hasJSONMediaType(r) {
		return nil, "", 0, unsupportedMedia.with()
	}
	if err != nil {
		return nil, "", 0, err
	}
	version := b.version()
	var action string
	assign(&action, b.string("action", true, enum(actions...)))
	return b, action, version, nil
}

func assign[T any](target, input *T) {
	if input != nil {
		*target = *input
	}
}

func queryEnum(values ...string) queryCheck {
	check := enum(values...)
	return func(value string) string {
		_, code := check(value)
		return code
	}
}

func queryID(value string) string {
	if _, ok := parseID(value); !ok {
		return "invalid_format"
	}
	return ""
}

func searchCheck(value string) string {
	_, code := name(100)(value)
	return code
}

func likeSearch(text string) *string {
	if text == "" {
		return nil
	}
	return new("%" + likeEscapes.Replace(asciiLower.Replace(strings.Trim(text, " "))) + "%")
}

func optionalID(text string) *int64 {
	if id, ok := parseID(text); ok {
		return &id
	}
	return nil
}

func optionalText(text string) *string {
	if text == "" {
		return nil
	}
	return &text
}

func invalidCombination() error {
	return validation.with(field("body", "", "invalid_combination"))
}
