package api

import (
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

type commentView struct {
	versioned
	Parent typedReference `json:"parent"`
	Author reference      `json:"author"`
	Body   string         `json:"body"`
}

func representComment(c db.Comment, parent parentKey, author string) commentView {
	return commentView{
		versioned{recordFields(c.ID, c.CreatedAt, c.UpdatedAt), c.Version},
		parent.reference(), reference{decimalID(c.AuthorMembershipID), author}, c.Body,
	}
}

func commentValues(comment db.Comment, parent parentKey) values {
	return values{"parent": parent.reference(), "authorId": decimalID(comment.AuthorMembershipID)}
}

func (s *server) listComments(c *gin.Context, org *organisationScope) (result, error) {
	parent, p, err := org.contributionPage(c, "work_order", "task")
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	orderID, taskID := parent.orderID(), parent.taskID()
	rows, err := org.queries.ListComments(ctx, db.ListCommentsParams{
		OrganisationID: org.id, WorkOrderID: orderID, TaskID: taskID,
		PageOffset: p.Offset, PageLimit: p.Limit,
	})
	if err != nil {
		return result{}, err
	}
	total, err := org.queries.CountComments(ctx, db.CountCommentsParams{OrganisationID: org.id, WorkOrderID: orderID, TaskID: taskID})
	if err != nil {
		return result{}, err
	}
	items := make([]commentView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representComment(row.Comment, parent.parentKey, row.AuthorName))
	}
	return result{status: http.StatusOK, value: page[commentView]{p, items, total}}, nil
}

func (s *server) createComment(c *gin.Context, org *organisationScope) (result, error) {
	if err := org.require("contribute"); err != nil {
		return result{}, err
	}
	var key parentKey
	var text *string
	if err := bindWorkJSON(c, func(b *object) {
		text = b.text("body", true, multiline(4000))
		if !b.has("parent") {
			b.reject("parent", "required")
		}
		b.nested("parent", func(parent *object) {
			assign(&key.kind, parent.text("type", true, oneOf("work_order", "task")))
			assign(&key.id, parent.id("id", true))
		})
	}); err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	parent, err := org.resolveParent(ctx, key)
	if err != nil {
		return result{}, err
	}
	if err := parent.requireWritable(); err != nil {
		return result{}, err
	}
	at := commandTime()
	comment, err := org.queries.CreateComment(ctx, db.CreateCommentParams{
		OrganisationID: org.id, AuthorMembershipID: org.actor.ID, WorkOrderID: key.orderID(),
		TaskID: key.taskID(), Body: *text, CommandTime: at,
	})
	if err != nil {
		return result{}, err
	}
	if err := org.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "created", nil,
		commentValues(comment, key), parent.ancestry()); err != nil {
		return result{}, err
	}
	author, err := org.queries.UserByID(ctx, org.userID)
	if err != nil {
		return result{}, err
	}
	recipients := []*int64{&parent.order.OwnerMembershipID}
	if parent.task != nil {
		recipients = append(recipients, parent.task.AssigneeMembershipID)
	} else {
		tasks, err := org.queries.ListUnfinishedTasks(ctx, db.ListUnfinishedTasksParams{
			OrganisationID: org.id, WorkOrderID: parent.order.ID,
		})
		if err != nil {
			return result{}, err
		}
		for _, task := range tasks {
			recipients = append(recipients, task.AssigneeMembershipID)
		}
	}
	batch := make(notificationBatch)
	batch.add("comment_added", "comment", comment.ID, parent.order, parent.task, recipients...)
	if err := s.enqueueNotifications(ctx, org, at, batch); err != nil {
		return result{}, err
	}
	return result{status: http.StatusCreated, value: representComment(comment, key, author.Name),
		location: org.workLocation("comments", comment.ID)}, nil
}

func (org *organisationScope) pathComment(c *gin.Context) (db.GetCommentRow, workParent, error) {
	id, err := pathID(c, "commentId")
	if err != nil {
		return db.GetCommentRow{}, workParent{}, err
	}
	ctx := c.Request.Context()
	row, err := visible(org.queries.GetComment(ctx, db.GetCommentParams{OrganisationID: org.id, ID: id}))
	if err != nil {
		return row, workParent{}, err
	}
	parent, err := org.resolveParent(ctx, contributionParent(nil, row.Comment.WorkOrderID, row.Comment.TaskID))
	// The parent reference is immutable, but the contribution can change
	// while this command waits for its parent lock.
	if err == nil && org.workWrite {
		row, err = visible(org.queries.GetComment(ctx, db.GetCommentParams{OrganisationID: org.id, ID: id}))
	}
	return row, parent, err
}

func (s *server) updateComment(c *gin.Context, org *organisationScope) (result, error) {
	row, parent, err := org.pathComment(c)
	if err != nil {
		return result{}, err
	}
	comment := row.Comment
	if comment.AuthorMembershipID != org.actor.ID || !org.has("contribute") {
		return result{}, forbidden.error()
	}
	var version int32
	var text *string
	if err := bindWorkJSON(c, func(b *object) {
		version = b.version()
		text = b.text("body", true, multiline(4000))
	}); err != nil {
		return result{}, err
	}
	if version != comment.Version {
		return result{}, stale.error()
	}
	if err := parent.requireWritable(); err != nil {
		return result{}, err
	}
	if *text != comment.Body {
		ctx, at := c.Request.Context(), commandTime()
		comment, err = org.queries.UpdateComment(ctx, db.UpdateCommentParams{
			OrganisationID: org.id, ID: comment.ID, Body: *text, CommandTime: at,
		})
		if err != nil {
			return result{}, err
		}
		if err := org.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "updated",
			values{}, values{}, parent.ancestry()); err != nil {
			return result{}, err
		}
	}
	return result{status: http.StatusOK, value: representComment(comment, parent.parentKey, row.AuthorName)}, nil
}

func (s *server) deleteComment(c *gin.Context, org *organisationScope) (result, error) {
	row, parent, err := org.pathComment(c)
	if err != nil {
		return result{}, err
	}
	comment := row.Comment
	if comment.AuthorMembershipID != org.actor.ID && !org.has("manage_work_orders") {
		return result{}, forbidden.error()
	}
	version, err := versionQuery(c)
	if err != nil {
		return result{}, err
	}
	if version != comment.Version {
		return result{}, stale.error()
	}
	if err := parent.requireWritable(); err != nil {
		return result{}, err
	}
	ctx, at := c.Request.Context(), commandTime()
	if err := org.queries.DeleteComment(ctx, db.DeleteCommentParams{OrganisationID: org.id, ID: comment.ID}); err != nil {
		return result{}, err
	}
	if err := org.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "deleted",
		commentValues(comment, parent.parentKey), nil, parent.ancestry()); err != nil {
		return result{}, err
	}
	return result{status: http.StatusNoContent}, nil
}
