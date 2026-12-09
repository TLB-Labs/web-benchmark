package work

import (
	"context"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

const Contribute = "contribute"

type ContributionParent struct {
	Type      string
	ID        int64
	ProjectID int64
	Order     models.WorkOrder
	Task      models.Task
}

func (s Scope) ContributionParent(ctx context.Context, kind string, id int64, lock bool) (ContributionParent, error) {
	parent := ContributionParent{Type: kind, ID: id}
	var err error
	switch kind {
	case "project":
		parent.ProjectID = id
		if lock {
			if _, err := s.lockProject(ctx, id); err != nil {
				return parent, err
			}
		}
		_, err = s.Project(ctx, id)
	case "work_order":
		if lock {
			if err := s.LockOrder(ctx, id); err != nil {
				return parent, err
			}
		}
		parent.Order, err = s.Order(ctx, id)
		parent.ProjectID = parent.Order.ProjectID
	case "task":
		if lock {
			if err := s.LockTaskOrder(ctx, id); err != nil {
				return parent, err
			}
		}
		parent.Task, err = s.Task(ctx, id)
		if err == nil {
			parent.Order, err = s.Order(ctx, parent.Task.WorkOrderID)
			parent.ProjectID = parent.Order.ProjectID
		}
	default:
		err = &db.NotFoundError{}
	}
	return parent, err
}

func (s Scope) CommentParent(ctx context.Context, row models.Comment, lock bool) (ContributionParent, error) {
	if row.TaskID != nil {
		return s.ContributionParent(ctx, "task", *row.TaskID, lock)
	}
	return s.ContributionParent(ctx, "work_order", *row.WorkOrderID, lock)
}

func (s Scope) AttachmentParent(ctx context.Context, row models.Attachment, lock bool) (ContributionParent, error) {
	switch {
	case row.ProjectID != nil:
		return s.ContributionParent(ctx, "project", *row.ProjectID, lock)
	case row.WorkOrderID != nil:
		return s.ContributionParent(ctx, "work_order", *row.WorkOrderID, lock)
	default:
		return s.ContributionParent(ctx, "task", *row.TaskID, lock)
	}
}

func (p ContributionParent) column() string { return p.Type + "_id" }

func (p ContributionParent) change(kind, action string, id int64) directory.Activity {
	change := directory.Activity{Type: kind, Action: action, ID: id, ParentType: &p.Type, ParentID: &p.ID}
	if p.Order.ID != 0 {
		change.WorkOrderID = &p.Order.ID
	}
	return change
}

func (p ContributionParent) values() map[string]string {
	return map[string]string{"type": p.Type, "id": strconv.FormatInt(p.ID, 10)}
}

func (p ContributionParent) CheckLifecycle(ctx context.Context, orgID int64) error {
	project, err := projectRows(inOrganisation("projects", orgID)).WhereEq("projects.id", p.ProjectID).
		Select("customers.state as customer_state").First[struct {
		models.Project
		CustomerState string
	}](ctx)
	if err != nil {
		return err
	}
	if project.State == "archived" || project.CustomerState == "archived" ||
		p.Order.State == "closed" || p.Order.State == "cancelled" {
		return directory.ErrLifecycle
	}
	return nil
}

func (s Scope) Comment(ctx context.Context, id int64) (models.Comment, error) {
	return inOrganisation("comments", s.orgID()).WhereEq("id", id).First[models.Comment](ctx)
}

func (s Scope) Attachment(ctx context.Context, id int64) (models.Attachment, error) {
	return inOrganisation("attachments", s.orgID()).WhereEq("id", id).First[models.Attachment](ctx)
}

type CommentRow struct {
	models.Comment
	AuthorName string
}

type AttachmentRow struct {
	models.Attachment
	UploaderName string
}

func (s Scope) ListComments(ctx context.Context, parent ContributionParent, page directory.Page) ([]CommentRow, int, error) {
	query := inOrganisation("comments", s.orgID()).WhereEq("comments."+parent.column(), parent.ID)
	rows := joinParent(query, "comments", "memberships", "author_membership_id").
		Join("users", "users.id", "=", "memberships.user_id").Select("comments.*", "users.name as author_name")
	return readPage[CommentRow](ctx, query, directory.Latest(rows, "comments.id", "comments.created_at", page))
}

func (s Scope) ListAttachments(ctx context.Context, parent ContributionParent, page directory.Page) ([]AttachmentRow, int, error) {
	query := inOrganisation("attachments", s.orgID()).WhereEq("attachments."+parent.column(), parent.ID)
	rows := joinParent(query, "attachments", "memberships", "uploader_membership_id").
		Join("users", "users.id", "=", "memberships.user_id").Select("attachments.*", "users.name as uploader_name")
	return readPage[AttachmentRow](ctx, query, directory.Latest(rows, "attachments.id", "attachments.created_at", page))
}

func (c Command) CreateComment(ctx context.Context, parent ContributionParent, text string) (models.Comment, error) {
	row := models.Comment{Versioned: c.created(), OrganisationID: c.orgID(),
		AuthorMembershipID: c.Membership.ID, Body: text}
	if err := parent.CheckLifecycle(ctx, c.orgID()); err != nil {
		return row, err
	}
	if parent.Type == "task" {
		row.TaskID = &parent.ID
	} else {
		row.WorkOrderID = &parent.ID
	}
	if err := model.Create(ctx, &row); err != nil {
		return row, err
	}
	change := parent.change("comment", "created", row.ID)
	change.After = commentValues(parent, row.AuthorMembershipID)
	if err := c.activity(ctx, change); err != nil {
		return row, err
	}
	return row, c.notifyComment(ctx, row.ID, parent)
}

func (c Command) UpdateComment(ctx context.Context, parent ContributionParent, row models.Comment, version int32, text string) (models.Comment, error) {
	if err := checkVersion(row.Versioned, version); err != nil {
		return row, err
	}
	if err := parent.CheckLifecycle(ctx, c.orgID()); err != nil {
		return row, err
	}
	if row.Body == text {
		return row, nil
	}
	if err := c.advance(ctx, "comments", row.Versioned, db.Values{"body": text}); err != nil {
		return row, err
	}
	row.Body, row.Version, row.UpdatedAt = text, row.Version+1, c.now
	change := parent.change("comment", "updated", row.ID)
	change.Before, change.After = map[string]any{}, map[string]any{}
	return row, c.activity(ctx, change)
}

func (c Command) DeleteComment(ctx context.Context, parent ContributionParent, row models.Comment, version int32) error {
	if err := checkVersion(row.Versioned, version); err != nil {
		return err
	}
	if err := parent.CheckLifecycle(ctx, c.orgID()); err != nil {
		return err
	}
	if err := model.Delete(ctx, &row); err != nil {
		return err
	}
	change := parent.change("comment", "deleted", row.ID)
	change.Before = commentValues(parent, row.AuthorMembershipID)
	return c.activity(ctx, change)
}

func commentValues(parent ContributionParent, authorID int64) map[string]any {
	return map[string]any{"parent": parent.values(), "authorId": strconv.FormatInt(authorID, 10)}
}

func (c Command) CreateAttachment(ctx context.Context, parent ContributionParent, row *models.Attachment) error {
	if err := parent.CheckLifecycle(ctx, c.orgID()); err != nil {
		return err
	}
	row.Record = c.created().Record
	row.OrganisationID, row.UploaderMembershipID = c.orgID(), c.Membership.ID
	switch parent.Type {
	case "project":
		row.ProjectID = &parent.ID
	case "work_order":
		row.WorkOrderID = &parent.ID
	case "task":
		row.TaskID = &parent.ID
	}
	if err := model.Create(ctx, row); err != nil {
		return err
	}
	change := parent.change("attachment", "created", row.ID)
	change.After = attachmentValues(parent, *row)
	return c.activity(ctx, change)
}

func (c Command) DeleteAttachment(ctx context.Context, parent ContributionParent, row models.Attachment) error {
	if err := parent.CheckLifecycle(ctx, c.orgID()); err != nil {
		return err
	}
	if err := model.Delete(ctx, &row); err != nil {
		return err
	}
	change := parent.change("attachment", "deleted", row.ID)
	change.Before = attachmentValues(parent, row)
	if err := c.activity(ctx, change); err != nil {
		return err
	}
	return jobs.Dispatch(ctx, jobs.DeleteFile{ObjectKey: row.ObjectKey})
}

func attachmentValues(parent ContributionParent, row models.Attachment) map[string]any {
	return map[string]any{"parent": parent.values(), "uploaderId": strconv.FormatInt(row.UploaderMembershipID, 10),
		"fileName": row.FileName, "mediaType": row.MediaType, "sizeBytes": row.SizeBytes}
}
