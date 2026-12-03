package jobs

import (
	"bufio"
	"context"
	"io"
	"strconv"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

const csvHeader = "customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency\r\n"

func writeReportCSV(ctx context.Context, q *db.Queries, destination io.Writer, report db.Report, currency string, allWork bool) error {
	writer := bufio.NewWriter(destination)
	if _, err := writer.WriteString(csvHeader); err != nil {
		return err
	}
	params := db.ListReportRowsParams{
		OrganisationID: report.OrganisationID, ProjectID: report.ProjectID, TimeZone: report.TimeZone,
		FromDate: report.FromDate, ToDate: report.ToDate, ActorID: report.RequesterMembershipID, AllWork: allWork, BatchLimit: 1000,
	}
	for {
		rows, err := q.ListReportRows(ctx, params)
		if err != nil {
			return err
		}
		for _, row := range rows {
			if err := writeReportRow(writer, row, currency); err != nil {
				return err
			}
		}
		if len(rows) < int(params.BatchLimit) {
			return writer.Flush()
		}
		last := rows[len(rows)-1]
		params.AfterNumber, params.AfterPosition, params.AfterTaskID = last.Number, last.Position, decimal(last.TaskID)
	}
}

func writeReportRow(writer *bufio.Writer, row db.ListReportRowsRow, currency string) error {
	estimated, actual := int64(row.EstimatedMinutes), int64(*row.ActualMinutes)
	fields := [...]string{
		csvText(row.CustomerName), csvText(row.ProjectName), decimal(row.Number), csvText(row.WorkOrderTitle),
		row.ClosedDate.Time.Format(time.DateOnly), csvText(row.TaskTitle), decimal(int64(row.Position)), csvText(row.AssigneeName),
		decimal(estimated), decimal(actual), decimal((estimated*row.HourlyRateMinor + 30) / 60),
		decimal((actual*row.HourlyRateMinor + 30) / 60), csvText(currency),
	}
	_, err := writer.WriteString(strings.Join(fields[:], ",") + "\r\n")
	return err
}

func decimal(value int64) string { return strconv.FormatInt(value, 10) }

// encoding/csv quotes leading whitespace and can replace embedded LF or drop
// CR when writing CRLF records. The contract preserves those cell bytes.
func csvText(text string) string {
	if len(text) > 0 && strings.ContainsRune("=+-@\t\r", rune(text[0])) {
		text = "'" + text
	}
	if strings.ContainsAny(text, ",\"\r\n") {
		return "\"" + strings.ReplaceAll(text, "\"", "\"\"") + "\""
	}
	return text
}
