package main

import (
	"context"
	"embed"
	"fmt"
	"io/fs"
	"log"
	"os"
	"runtime/debug"
	"strings"
	"time"

	"github.com/pressly/goose/v3"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

type Record struct {
	ID        int64     `gorm:"primaryKey;autoIncrement"`
	CreatedAt time.Time `gorm:"type:timestamptz(6);not null;default:now()"`
	UpdatedAt time.Time `gorm:"type:timestamptz(6);not null;default:now()"`
}

type Owned struct {
	Record
	OrganisationID int64        `gorm:"not null"`
	Organisation   Organisation `gorm:"foreignKey:OrganisationID;references:ID"`
}

type Organisation struct {
	Record
	Name string `gorm:"type:text;not null"`
}

type Membership struct {
	Owned
	InvitedEmail string `gorm:"type:text;not null"`
}

type Project struct {
	Owned
	Title string `gorm:"type:text;not null"`
}

type WorkOrderCounter struct {
	Owned
	LastNumber int64 `gorm:"not null;default:0;check:work_order_counters_last_number_check,last_number >= 0"`
}

type WorkOrder struct {
	Owned
	ProjectID         int64      `gorm:"not null"`
	Project           Project    `gorm:"foreignKey:OrganisationID,ProjectID;references:OrganisationID,ID"`
	OwnerMembershipID int64      `gorm:"not null"`
	OwnerMembership   Membership `gorm:"foreignKey:OrganisationID,OwnerMembershipID;references:OrganisationID,ID"`
	Number            int64      `gorm:"not null;check:work_orders_number_check,number > 0"`
	Title             string     `gorm:"type:text;not null"`
	Tasks             []Task     `gorm:"foreignKey:OrganisationID,WorkOrderID;references:OrganisationID,ID"`
	Comments          []Comment  `gorm:"foreignKey:OrganisationID,WorkOrderID;references:OrganisationID,ID"`
}

type Task struct {
	Owned
	WorkOrderID          int64     `gorm:"not null"`
	WorkOrder            WorkOrder `gorm:"foreignKey:OrganisationID,WorkOrderID;references:OrganisationID,ID"`
	AssigneeMembershipID *int64
	AssigneeMembership   *Membership `gorm:"foreignKey:OrganisationID,AssigneeMembershipID;references:OrganisationID,ID"`
	Title                string      `gorm:"type:text;not null"`
	Comments             []Comment   `gorm:"foreignKey:OrganisationID,TaskID;references:OrganisationID,ID"`
}

type Comment struct {
	Owned
	AuthorMembershipID int64      `gorm:"not null"`
	AuthorMembership   Membership `gorm:"foreignKey:OrganisationID,AuthorMembershipID;references:OrganisationID,ID"`
	WorkOrderID        *int64
	WorkOrder          *WorkOrder `gorm:"foreignKey:OrganisationID,WorkOrderID;references:OrganisationID,ID"`
	TaskID             *int64
	Task               *Task  `gorm:"foreignKey:OrganisationID,TaskID;references:OrganisationID,ID"`
	Body               string `gorm:"type:text;not null;check:comments_check,num_nonnulls(work_order_id, task_id) = 1"`
}

type Attachment struct {
	Owned
	UploaderMembershipID int64      `gorm:"not null"`
	UploaderMembership   Membership `gorm:"foreignKey:OrganisationID,UploaderMembershipID;references:OrganisationID,ID"`
	ProjectID            *int64
	Project              *Project `gorm:"foreignKey:OrganisationID,ProjectID;references:OrganisationID,ID"`
	WorkOrderID          *int64
	WorkOrder            *WorkOrder `gorm:"foreignKey:OrganisationID,WorkOrderID;references:OrganisationID,ID"`
	TaskID               *int64
	Task                 *Task  `gorm:"foreignKey:OrganisationID,TaskID;references:OrganisationID,ID"`
	ObjectKey            string `gorm:"type:text;not null;unique;check:attachments_check,num_nonnulls(project_id, work_order_id, task_id) = 1"`
}

func must(err error) {
	if err != nil {
		log.Fatal(err)
	}
}

func require(ok bool, label string) {
	if !ok {
		log.Fatal(label)
	}
}

func ptr(id int64) *int64 { return &id }

type ddlLogger struct{ logger.Interface }

func (ddlLogger) Trace(_ context.Context, _ time.Time, statement func() (string, int64), err error) {
	sql, _ := statement()
	if strings.HasPrefix(sql, "ALTER ") || strings.HasPrefix(sql, "CREATE ") || strings.HasPrefix(sql, "DROP ") {
		fmt.Println(sql)
		if err != nil {
			fmt.Println(err)
		}
	}
}

//go:embed migrations/*.sql
var migrations embed.FS

func main() {
	info, _ := debug.ReadBuildInfo()
	fmt.Println(info.GoVersion)
	for _, dependency := range info.Deps {
		if dependency.Path == "gorm.io/gorm" || dependency.Path == "gorm.io/driver/postgres" || dependency.Path == "github.com/pressly/goose/v3" {
			fmt.Printf("%s %s\n", dependency.Path, dependency.Version)
		}
	}
	db, err := gorm.Open(postgres.Open(os.Getenv("DATABASE_URL")))
	must(err)
	sqlDB, err := db.DB()
	must(err)
	defer sqlDB.Close()
	source, err := fs.Sub(migrations, "migrations")
	must(err)
	provider, err := goose.NewProvider(goose.DialectPostgres, sqlDB, source)
	must(err)
	migrationResults, err := provider.Up(context.Background())
	must(err)
	require(len(migrationResults) == 1, "goose applied canonical marker")
	version, err := provider.GetDBVersion(context.Background())
	must(err)
	require(version == 1, "goose initial marker")
	fmt.Println("PASS goose_db_version recorded canonical marker (version 1)")

	const organisation int64 = 5000000001
	const member int64 = 5100000001
	const orderID int64 = 5300000001
	owner := Owned{OrganisationID: organisation}
	instant, err := time.Parse(time.RFC3339Nano, "2026-12-03T12:34:56.123456+00:00")
	must(err)
	var order WorkOrder
	must(db.Where("organisation_id = ?", organisation).First(&order, orderID).Error)
	task := Task{Owned: owner, Title: "Inspect"}
	task.CreatedAt = instant
	must(db.Model(&order).Association("Tasks").Append(&task))
	comment := Comment{Owned: owner, AuthorMembershipID: member, Body: "Task note"}
	must(db.Model(&task).Association("Comments").Append(&comment))
	orderComment := Comment{Owned: owner, AuthorMembershipID: member, Body: "Work order note"}
	must(db.Model(&order).Association("Comments").Append(&orderComment))
	attachment := Attachment{Owned: owner, UploaderMembershipID: member, TaskID: ptr(task.ID), ObjectKey: "task-file"}
	must(db.Create(&attachment).Error)

	var loadedTask Task
	must(db.Preload("WorkOrder").First(&loadedTask, task.ID).Error)
	require(loadedTask.WorkOrder.ID == orderID, "task work order")
	var loadedComment Comment
	must(db.Preload("Task").First(&loadedComment, comment.ID).Error)
	require(loadedComment.Task != nil && loadedComment.Task.ID == task.ID, "comment task")
	var loadedAttachment Attachment
	must(db.Preload("Task").First(&loadedAttachment, attachment.ID).Error)
	require(loadedAttachment.Task != nil && loadedAttachment.Task.ID == task.ID, "attachment task")
	var loadedOrder WorkOrder
	must(db.Preload("Tasks.Comments").Preload("Comments").First(&loadedOrder, orderID).Error)
	require(len(loadedOrder.Tasks) == 1 && loadedOrder.Tasks[0].ID == task.ID, "work order tasks")
	require(len(loadedOrder.Tasks[0].Comments) == 1 && loadedOrder.Tasks[0].Comments[0].Body == "Task note", "task comments")
	require(len(loadedOrder.Comments) == 1 && loadedOrder.Comments[0].Body == "Work order note", "work order comments")
	fmt.Printf("PASS association writes and reads, composite Preload, task ID %d\n", task.ID)

	probe, err := gorm.Open(postgres.Open(os.Getenv("DRIFT_DATABASE_URL")), &gorm.Config{
		Logger: ddlLogger{logger.Default.LogMode(logger.Error)},
	})
	must(err)
	fmt.Println("GORM AutoMigrate on a separate disposable schema clone")
	err = probe.AutoMigrate(&Organisation{}, &Membership{}, &Project{}, &WorkOrderCounter{}, &WorkOrder{}, &Task{}, &Comment{}, &Attachment{})
	if err != nil {
		fmt.Printf("FAIL GORM AutoMigrate: %v\n", err)
	}
}
