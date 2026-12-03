package api

import (
	"encoding/json"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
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
	workName        = nameRule(160)
	searchText      = nameRule(100)
	likeEscapes     = strings.NewReplacer(`\`, `\\`, "%", `\%`, "_", `\_`)
)

func multiline(maximum int) textRule {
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

func (b *object) has(key string) bool {
	_, present := b.fields[key]
	return present
}

func (b *object) nullableString(key string, check func(string) (string, string), previous *string) *string {
	if !b.has(key) {
		return previous
	}
	if string(b.fields[key]) == "null" {
		b.field(key, false)
		return nil
	}
	return b.text(key, false, check)
}

func (b *object) amount(key string, required bool, maximum int64) *int64 {
	value := b.text(key, required, func(s string) (string, string) {
		if !unsigned.MatchString(s) {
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

func (b *object) date(key string) pgtype.Date {
	var result pgtype.Date
	b.nullableString(key, func(value string) (string, string) {
		date, err := time.Parse(time.DateOnly, value)
		if err != nil || !datePattern.MatchString(value) || date.Year() < 1 {
			return value, "invalid_format"
		}
		result = pgtype.Date{Time: date, Valid: true}
		return value, ""
	}, nil)
	return result
}

func (b *object) scheduleTime(key string, previous pgtype.Timestamptz) pgtype.Timestamptz {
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

func (b *object) taskIDs() []int64 {
	raw := b.field("taskIds", true)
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
		item := object{path: "/taskIds", fields: map[string]json.RawMessage{index: raw}, issues: b.issues}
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
	}
	return ids
}

func assign[T any](target, input *T) {
	if input != nil {
		*target = *input
	}
}

func queryEnum(values ...string) queryRule {
	check := oneOf(values...)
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
	_, code := searchText(value)
	return code
}

func likeSearch(text string) *string {
	if text == "" {
		return nil
	}
	return new("%" + likeEscapes.Replace(strings.Map(func(r rune) rune {
		if 'A' <= r && r <= 'Z' {
			return r + ('a' - 'A')
		}
		return r
	}, strings.Trim(text, " "))) + "%")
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

// A valid action selects its permission before the remaining query and body
// checks, including the media type. The same strict JSON parse feeds both.
type transitionJSON struct {
	actions   []string
	authorize func(string) error
}

func (transitionJSON) Name() string { return "contract transition JSON" }

func (b transitionJSON) Bind(r *http.Request, destination any) error {
	raw, syntaxErr := readJSONValue(r.Body)
	if syntaxErr == nil && raw[0] == '{' {
		var fields map[string]json.RawMessage
		_ = json.Unmarshal(raw, &fields)
		var action string
		if json.Unmarshal(fields["action"], &action) == nil && slices.Contains(b.actions, action) {
			if err := b.authorize(action); err != nil {
				return err
			}
		}
	}
	if _, err := validateRawQuery(r.URL, nil); err != nil {
		return err
	}
	if !hasJSONMedia(r) {
		return unsupportedMedia.error()
	}
	if syntaxErr != nil {
		return syntaxErr
	}
	return destination.(bodyInput).decode(raw)
}

func bindTransition(c *gin.Context, actions []string, authorize func(string) error, read func(*object, string)) (string, int32, error) {
	var action string
	var version int32
	err := bindContract(c, func(body *object) {
		assign(&action, body.text("action", true, oneOf(actions...)))
		version = body.version()
		read(body, action)
	}, transitionJSON{actions: actions, authorize: authorize})
	return action, version, err
}

func bindWorkJSON(c *gin.Context, read bindFields) error {
	if err := noQuery(c); err != nil {
		return err
	}
	return bindJSON(c, read)
}

func (o *object) requireCombination(valid bool) {
	if !valid && len(o.fields) == 0 && len(*o.issues) == 0 {
		*o.issues = append(*o.issues, issue("body", o.path, "invalid_combination"))
	}
}

func (o *object) integer(key string, required bool, minimum, maximum int32) *int32 {
	raw := o.field(key, required)
	if raw == nil {
		return nil
	}
	if !integerJSON.Match(raw) {
		o.reject(key, "invalid_type")
		return nil
	}
	n, err := strconv.ParseInt(string(raw), 10, 32)
	if err != nil || n < int64(minimum) || n > int64(maximum) {
		o.reject(key, "out_of_range")
		return nil
	}
	return new(int32(n))
}
