package work

import (
	"context"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/model"
)

func (c Command) DeleteTask(ctx context.Context, order models.WorkOrder, task models.Task, version int32) error {
	if err := checkVersion(task.Versioned, version); err != nil {
		return err
	}
	if _, err := c.lockActiveProject(ctx, order.ProjectID); err != nil {
		return err
	}
	if order.State != "draft" || task.State != "to_do" {
		return directory.ErrLifecycle
	}
	if err := c.lockMemberships(ctx, task.AssigneeMembershipID); err != nil {
		return err
	}
	if err := c.deleteTaskContributions(ctx, task); err != nil {
		return err
	}
	if err := model.Delete(ctx, &task); err != nil {
		return err
	}
	if err := c.taskActivity(ctx, task, "deleted", taskValues(task), nil); err != nil {
		return err
	}
	return c.advanceOrder(ctx, order)
}

func (c Command) deleteTaskContributions(ctx context.Context, task models.Task) error {
	comments, err := inOrganisation("comments", c.orgID()).WhereEq("task_id", task.ID).
		Select("id", "author_membership_id").DeleteReturning[[]struct {
		ID                 int64
		AuthorMembershipID int64
	}](ctx)
	if err != nil {
		return err
	}
	parentType := "task"
	parent := map[string]string{"type": parentType, "id": strconv.FormatInt(task.ID, 10)}
	change := directory.Activity{Action: "deleted", ParentType: &parentType, ParentID: &task.ID, WorkOrderID: &task.WorkOrderID}
	for _, comment := range comments {
		change.Type, change.ID = "comment", comment.ID
		change.Before = map[string]any{"parent": parent, "authorId": strconv.FormatInt(comment.AuthorMembershipID, 10)}
		if err := c.activity(ctx, change); err != nil {
			return err
		}
	}

	attachments, err := inOrganisation("attachments", c.orgID()).WhereEq("task_id", task.ID).
		Select("id", "uploader_membership_id", "file_name", "media_type", "size_bytes", "object_key").DeleteReturning[[]struct {
		ID                   int64
		UploaderMembershipID int64
		ObjectKey            string
		FileName             string
		MediaType            string
		SizeBytes            int32
	}](ctx)
	if err != nil {
		return err
	}
	for _, attachment := range attachments {
		change.Type, change.ID = "attachment", attachment.ID
		change.Before = map[string]any{"parent": parent, "uploaderId": strconv.FormatInt(attachment.UploaderMembershipID, 10),
			"fileName": attachment.FileName, "mediaType": attachment.MediaType, "sizeBytes": attachment.SizeBytes}
		if err := c.activity(ctx, change); err != nil {
			return err
		}
		if err := jobs.Dispatch(ctx, jobs.DeleteFile{ObjectKey: attachment.ObjectKey}); err != nil {
			return err
		}
	}
	return nil
}
