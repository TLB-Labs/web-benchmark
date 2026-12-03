package reports

import (
	"bufio"
	"strconv"
	"strings"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
)

const csvHeader = "customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency\r\n"

func writeRow(w *bufio.Writer, row work.ReportRow, currency string) error {
	name := ""
	if row.AssigneeName != nil {
		name = *row.AssigneeName
	}
	fields := []string{
		escapeCell(row.CustomerName), escapeCell(row.ProjectName), strconv.FormatInt(row.WorkOrderNumber, 10),
		escapeCell(row.WorkOrderTitle), row.WorkOrderClosedDate, escapeCell(row.TaskTitle),
		strconv.FormatInt(int64(row.TaskPosition), 10), escapeCell(name),
		strconv.FormatInt(int64(row.EstimatedMinutes), 10), strconv.FormatInt(int64(row.ActualMinutes), 10),
		strconv.FormatInt(work.TaskValue(row.EstimatedMinutes, row.HourlyRateMinor), 10),
		strconv.FormatInt(work.TaskValue(row.ActualMinutes, row.HourlyRateMinor), 10), currency,
	}
	_, err := w.WriteString(strings.Join(fields, ",") + "\r\n")
	return err
}

// encoding/csv adds quotes for some whitespace and normalises CR/LF with
// UseCRLF. The contract instead preserves raw embedded CR and LF and defines
// exactly which cells are quoted.
func escapeCell(value string) string {
	if len(value) > 0 && strings.ContainsRune("=+-@\t\r", rune(value[0])) {
		value = "'" + value
	}
	if strings.ContainsAny(value, ",\"\r\n") {
		value = `"` + strings.ReplaceAll(value, `"`, `""`) + `"`
	}
	return value
}
