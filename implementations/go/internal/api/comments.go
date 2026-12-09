package api

import (
	"net/http"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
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
		parent.reference(), reference{publicID(c.AuthorMembershipID), author}, c.Body,
	}
}

func commentValues(comment db.Comment, parent parentKey) activityValues {
	return activityValues{"parent": parent.reference(), "authorId": publicID(comment.AuthorMembershipID)}
}

func (s *Server) listComments(r *http.Request, sc scope) (response, error) {
	parent, p, err := sc.contributionPage(r, "work_order", "task")
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	orderID, taskID := parent.orderID(), parent.taskID()
	rows, err := sc.queries.ListComments(ctx, db.ListCommentsParams{
		OrganisationID: sc.organisationID, WorkOrderID: orderID, TaskID: taskID,
		PageOffset: p.offset, PageLimit: p.limit,
	})
	if err != nil {
		return response{}, err
	}
	total, err := sc.queries.CountComments(ctx, db.CountCommentsParams{OrganisationID: sc.organisationID, WorkOrderID: orderID, TaskID: taskID})
	if err != nil {
		return response{}, err
	}
	items := make([]commentView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representComment(row.Comment, parent.parentKey, row.AuthorName))
	}
	return response{status: http.StatusOK, body: page[commentView]{items, p.offset, p.limit, total}}, nil
}

func (s *Server) createComment(r *http.Request, sc scope) (response, error) {
	if err := sc.require("contribute"); err != nil {
		return response{}, err
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	text := b.string("body", true, multiline(4000))
	if !b.has("parent") {
		b.reject("parent", "required")
	}
	var key parentKey
	if nested := b.object("parent"); nested != nil {
		assign(&key.kind, nested.string("type", true, enum("work_order", "task")))
		assign(&key.id, nested.id("id", true))
		b.fields = append(b.fields, nested.collect()...)
	}
	if err := b.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	parent, err := sc.resolveParent(ctx, key)
	if err != nil {
		return response{}, err
	}
	if err := parent.requireWritable(); err != nil {
		return response{}, err
	}
	at := s.clock.now()
	comment, err := sc.queries.CreateComment(ctx, db.CreateCommentParams{
		OrganisationID: sc.organisationID, AuthorMembershipID: sc.actor.ID, WorkOrderID: key.orderID(),
		TaskID: key.taskID(), Body: *text, CommandTime: at,
	})
	if err != nil {
		return response{}, err
	}
	if err := sc.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "created", nil,
		commentValues(comment, key), parent.ancestry()); err != nil {
		return response{}, err
	}
	author, err := sc.queries.GetUser(ctx, sc.userID)
	if err != nil {
		return response{}, err
	}
	recipients := []*int64{&parent.order.OwnerMembershipID}
	if parent.task != nil {
		recipients = append(recipients, parent.task.AssigneeMembershipID)
	} else {
		tasks, err := sc.queries.ListUnfinishedTasks(ctx, db.ListUnfinishedTasksParams{
			OrganisationID: sc.organisationID, WorkOrderID: parent.order.ID,
		})
		if err != nil {
			return response{}, err
		}
		for _, task := range tasks {
			recipients = append(recipients, task.AssigneeMembershipID)
		}
	}
	batch := make(notificationBatch)
	batch.add("comment_added", "comment", comment.ID, parent.order, parent.task, recipients...)
	if err := s.enqueueNotifications(ctx, sc, at, batch); err != nil {
		return response{}, err
	}
	return response{status: http.StatusCreated, body: representComment(comment, key, author.Name),
		location: sc.workLocation("comments", comment.ID)}, nil
}

func (sc scope) pathComment(r *http.Request) (db.GetCommentRow, workParent, error) {
	id, err := pathID(r, "commentId")
	if err != nil {
		return db.GetCommentRow{}, workParent{}, err
	}
	ctx := r.Context()
	row, err := visible(sc.queries.GetComment(ctx, db.GetCommentParams{OrganisationID: sc.organisationID, ID: id}))
	if err != nil {
		return row, workParent{}, err
	}
	parent, err := sc.resolveParent(ctx, contributionParent(nil, row.Comment.WorkOrderID, row.Comment.TaskID))
	// The parent reference is immutable, but the contribution can change
	// while this command waits for its parent lock.
	if err == nil && sc.workWrite {
		row, err = visible(sc.queries.GetComment(ctx, db.GetCommentParams{OrganisationID: sc.organisationID, ID: id}))
	}
	return row, parent, err
}

func (s *Server) updateComment(r *http.Request, sc scope) (response, error) {
	row, parent, err := sc.pathComment(r)
	if err != nil {
		return response{}, err
	}
	comment := row.Comment
	if comment.AuthorMembershipID != sc.actor.ID || !sc.has("contribute") {
		return response{}, forbidden.with()
	}
	b, err := workBody(r)
	if err != nil {
		return response{}, err
	}
	version, text := b.version(), b.string("body", true, multiline(4000))
	if err := b.finish(); err != nil {
		return response{}, err
	}
	if version != comment.Version {
		return response{}, stale.with()
	}
	if err := parent.requireWritable(); err != nil {
		return response{}, err
	}
	if *text != comment.Body {
		ctx, at := r.Context(), s.clock.now()
		comment, err = sc.queries.UpdateComment(ctx, db.UpdateCommentParams{
			OrganisationID: sc.organisationID, ID: comment.ID, Body: *text, CommandTime: at,
		})
		if err != nil {
			return response{}, err
		}
		if err := sc.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "updated",
			activityValues{}, activityValues{}, parent.ancestry()); err != nil {
			return response{}, err
		}
	}
	return response{status: http.StatusOK, body: representComment(comment, parent.parentKey, row.AuthorName)}, nil
}

func (s *Server) deleteComment(r *http.Request, sc scope) (response, error) {
	row, parent, err := sc.pathComment(r)
	if err != nil {
		return response{}, err
	}
	comment := row.Comment
	if comment.AuthorMembershipID != sc.actor.ID && !sc.has("manage_work_orders") {
		return response{}, forbidden.with()
	}
	version, err := deleteVersion(r)
	if err != nil {
		return response{}, err
	}
	if version != comment.Version {
		return response{}, stale.with()
	}
	if err := parent.requireWritable(); err != nil {
		return response{}, err
	}
	ctx, at := r.Context(), s.clock.now()
	if err := sc.queries.DeleteComment(ctx, db.DeleteCommentParams{OrganisationID: sc.organisationID, ID: comment.ID}); err != nil {
		return response{}, err
	}
	if err := sc.activity(at).recordWithAncestry(ctx, "comment", comment.ID, "deleted",
		commentValues(comment, parent.parentKey), nil, parent.ancestry()); err != nil {
		return response{}, err
	}
	return response{status: http.StatusNoContent}, nil
}
