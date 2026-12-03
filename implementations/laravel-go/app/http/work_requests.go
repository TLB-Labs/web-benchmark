package httpapi

import (
	"encoding/json/jsontext"
	json "encoding/json/v2"
	"math"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/validation/rule"
	"go.laravel.com/web"
)

var (
	archiveStates = []string{"active", "archived"}
	lineEndings   = strings.NewReplacer("\r\n", "\n", "\r", "\n")
	phoneFormat   = rule.Regex(`^\+[1-9][0-9]{1,14}$`).Message("invalid_format")
	instantFormat = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])$`)
	unsigned      = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)
)

func assignValue[T any](target *T, value *T) {
	if value != nil {
		*target = *value
	}
}

// nullableField retains omitted fields and treats a present JSON null as an
// explicit clear. The supplied parser handles any other present value.
func nullableField[T any](b *body, key string, target **T, parse func() *T) {
	raw, present := b.members[key]
	if !present {
		return
	}
	if raw.Kind() == 'n' {
		delete(b.members, key)
		*target = nil
		return
	}
	*target = parse()
}

func (b *body) multiline(key string, required bool, maximum int) *string {
	return b.boundedText(key, required, maximum, lineEndings.Replace, true)
}

func (b *body) minorAmount(key string, required bool, maximum int64) *int64 {
	raw := b.text(key, required, nil, rule.Required.Message("invalid_format"),
		textRule("invalid_format", unsigned.MatchString))
	if raw == nil {
		return nil
	}
	value, err := strconv.ParseInt(*raw, 10, 64)
	if err != nil || value > maximum {
		b.add(key, "out_of_range")
		return nil
	}
	return &value
}

func (b *body) calendarDate(key string) *time.Time {
	raw := b.text(key, false, nil)
	if raw == nil {
		return nil
	}
	value, err := time.Parse(time.DateOnly, *raw)
	if err != nil || value.Year() == 0 {
		b.add(key, "invalid_format")
		return nil
	}
	return &value
}

func (b *body) scheduleInstant(key string) *time.Time {
	raw := b.text(key, false, nil)
	if raw == nil {
		return nil
	}
	value, err := time.Parse(time.RFC3339Nano, *raw)
	if err != nil || !instantFormat.MatchString(*raw) ||
		strings.HasPrefix(*raw, "0000-") || strings.HasSuffix(*raw, "-00:00") {
		b.add(key, "invalid_format")
		return nil
	}
	value = value.UTC()
	if value.Year() < 1 || value.Year() > 9999 {
		b.add(key, "out_of_range")
		return nil
	}
	return &value
}

// Patch fields are checked before filling the proposed record, so an explicit
// no-op still counts as a submitted field.
func (b *body) patch(allowState bool) (version int32, stateOnly bool) {
	version = b.version()
	_, stateOnly = b.members["state"]
	b.requireChange(len(b.members) != 0)
	if allowState && stateOnly && len(b.members) != 1 {
		b.fields = append(b.fields, field("body", "", "invalid_combination"))
	}
	return version, stateOnly
}

func customerInput(b *body, row models.Customer, create bool) (models.Customer, int32, bool, error) {
	var version int32
	var stateOnly bool
	if !create {
		version, stateOnly = b.patch(true)
		assignValue(&row.State, b.choice("state", false, archiveStates...))
	}
	assignValue(&row.Name, b.name("name", create, 160))
	nullableField(b, "contactName", &row.ContactName, func() *string { return b.name("contactName", false, 120) })
	nullableField(b, "email", &row.Email, func() *string { return b.emailField(false) })
	nullableField(b, "phone", &row.Phone, func() *string {
		return b.text("phone", false, nil, rule.Required.Message("invalid_format"), phoneFormat)
	})
	nullableField(b, "postalAddress", &row.PostalAddress, func() *string { return b.multiline("postalAddress", false, 500) })
	nullableField(b, "notes", &row.Notes, func() *string { return b.multiline("notes", false, 4000) })
	return row, version, stateOnly, b.finish()
}

func projectInput(b *body, row models.Project, create bool) (models.Project, int32, bool, error) {
	var version int32
	var stateOnly bool
	if create {
		assignValue(&row.CustomerID, b.id("customerId", true))
	} else {
		version, stateOnly = b.patch(true)
		assignValue(&row.State, b.choice("state", false, archiveStates...))
	}
	assignValue(&row.Name, b.name("name", create, 160))
	assignValue(&row.BudgetMinor, b.minorAmount("budgetMinor", create, 1_000_000_000_000))
	nullableField(b, "description", &row.Description, func() *string { return b.multiline("description", false, 4000) })
	return row, version, stateOnly, b.finish()
}

func orderInput(b *body, row models.WorkOrder, create bool) (models.WorkOrder, int32, error) {
	var version int32
	if create {
		assignValue(&row.ProjectID, b.id("projectId", true))
		row.Priority = "normal"
	} else {
		version, _ = b.patch(false)
	}
	assignValue(&row.Title, b.name("title", create, 160))
	assignValue(&row.OwnerMembershipID, b.id("ownerId", create))
	assignValue(&row.Priority, b.choice("priority", false, work.Priorities...))
	nullableField(b, "description", &row.Description, func() *string { return b.multiline("description", false, 4000) })
	nullableField(b, "dueDate", &row.DueDate, func() *time.Time { return b.calendarDate("dueDate") })
	return row, version, b.finish()
}

func taskInput(b *body, row models.Task, create bool) (models.Task, int32, bool, error) {
	var version int32
	if !create {
		version, _ = b.patch(false)
	}
	var editsDetails bool
	for _, key := range []string{"title", "description", "position", "estimatedMinutes", "hourlyRateMinor"} {
		if _, present := b.members[key]; present {
			editsDetails = true
			break
		}
	}
	_, starts := b.members["scheduledStart"]
	_, ends := b.members["scheduledEnd"]
	assignValue(&row.Title, b.name("title", create, 160))
	assignValue(&row.Position, b.integer("position", create, 1, 1_000_000))
	assignValue(&row.EstimatedMinutes, b.integer("estimatedMinutes", create, 0, 525_600))
	assignValue(&row.HourlyRateMinor, b.minorAmount("hourlyRateMinor", create, 1_000_000_000))
	nullableField(b, "description", &row.Description, func() *string { return b.multiline("description", false, 4000) })
	nullableField(b, "assigneeId", &row.AssigneeMembershipID, func() *int64 { return b.id("assigneeId", false) })
	nullableField(b, "scheduledStart", &row.ScheduledStart, func() *time.Time { return b.scheduleInstant("scheduledStart") })
	nullableField(b, "scheduledEnd", &row.ScheduledEnd, func() *time.Time { return b.scheduleInstant("scheduledEnd") })
	if err := b.finish(); err != nil {
		return row, version, editsDetails, err
	}
	if starts != ends || (row.ScheduledStart == nil) != (row.ScheduledEnd == nil) ||
		(row.ScheduledStart != nil && (row.AssigneeMembershipID == nil || !row.ScheduledEnd.After(*row.ScheduledStart))) {
		return row, version, editsDetails, invalid.with(field("body", "", "invalid_combination"))
	}
	return row, version, editsDetails, nil
}

func transitionInput(b *body, actions []string) (work.Transition, error) {
	var input work.Transition
	input.Version = b.version()
	assignValue(&input.Action, b.choice("action", true, actions...))
	switch input.Action {
	case "cancel", "block":
		input.Reason = b.multiline("reason", true, 500)
	case "refuse_sign_off":
		input.Reason = b.multiline("reason", true, 500)
		input.TaskIDs = b.taskIDs()
	case "finish":
		input.ActualMinutes = b.integer("actualMinutes", true, 0, 525_600)
	}
	return input, b.finish()
}

func (b *body) taskIDs() []int64 {
	raw := b.take("taskIds", true, '[')
	if raw == nil {
		return nil
	}
	var items []jsontext.Value
	if err := json.Unmarshal(raw, &items); err != nil {
		b.add("taskIds", "invalid_type")
		return nil
	}
	if len(items) == 0 {
		b.add("taskIds", "out_of_range")
	}
	ids := make([]int64, 0, len(items))
	seen := make(map[int64]bool, len(items))
	for i, item := range items {
		path := b.prefix + "/taskIds/" + strconv.Itoa(i)
		var rawID string
		if item.Kind() != '"' || json.Unmarshal(item, &rawID) != nil {
			b.fields = append(b.fields, field("body", path, "invalid_type"))
			continue
		}
		id, ok := canonicalNumber(rawID, 1, math.MaxInt64)
		if !ok {
			b.fields = append(b.fields, field("body", path, "invalid_format"))
			continue
		}
		if seen[id] {
			b.fields = append(b.fields, field("body", path, "duplicate"))
			continue
		}
		seen[id] = true
		ids = append(ids, id)
	}
	return ids
}

func searchQuery(raw string) string {
	q := trimSpaces(raw)
	if q == "" || utf8.RuneCountInString(q) > 100 {
		return "out_of_range"
	}
	if strings.ContainsFunc(q, unicode.IsControl) || !strings.ContainsFunc(q, func(r rune) bool { return !unicode.IsSpace(r) }) {
		return "invalid_format"
	}
	return ""
}

func workOrderPage(r *web.Request) (directory.Page, work.OrderFilters, error) {
	id := queryNumber(1, math.MaxInt64)
	boolean := queryChoice("true", "false")
	page, raw, err := pageParameters(r, map[string]queryRule{
		"projectId": id, "ownerId": id, "assigneeId": id, "q": searchQuery,
		"state": queryChoice(work.OrderStates...), "priority": queryChoice(work.Priorities...),
		"overdue": boolean, "includeArchived": boolean,
	})
	if err != nil {
		return page, work.OrderFilters{}, err
	}
	filter := work.OrderFilters{
		Search: lowerASCII(trimSpaces(raw["q"])), State: raw["state"], Priority: raw["priority"],
		IncludeArchived: raw["includeArchived"] == "true",
	}
	filter.ProjectID, _ = strconv.ParseInt(raw["projectId"], 10, 64)
	filter.OwnerID, _ = strconv.ParseInt(raw["ownerId"], 10, 64)
	filter.AssigneeID, _ = strconv.ParseInt(raw["assigneeId"], 10, 64)
	if number, ok := canonicalNumber(filter.Search, 1, math.MaxInt64); ok {
		filter.SearchNumber = number
	}
	if raw["overdue"] != "" {
		value := raw["overdue"] == "true"
		filter.Overdue = &value
	}
	return page, filter, nil
}
