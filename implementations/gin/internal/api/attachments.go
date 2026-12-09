package api

import (
	"fmt"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
)

type attachmentView struct {
	record
	Parent    typedReference `json:"parent"`
	Uploader  reference      `json:"uploader"`
	FileName  string         `json:"fileName"`
	MediaType string         `json:"mediaType"`
	SizeBytes int32          `json:"sizeBytes"`
}

func representAttachment(a db.Attachment, parent parentKey, uploader string) attachmentView {
	return attachmentView{recordFields(a.ID, a.CreatedAt, a.UpdatedAt), parent.reference(),
		reference{decimalID(a.UploaderMembershipID), uploader}, a.FileName, a.MediaType, a.SizeBytes}
}

func attachmentValues(a db.Attachment, parent parentKey) values {
	return values{"parent": parent.reference(), "uploaderId": decimalID(a.UploaderMembershipID),
		"fileName": a.FileName, "mediaType": a.MediaType, "sizeBytes": a.SizeBytes}
}

func (s *server) listAttachments(c *gin.Context, org *organisationScope) (result, error) {
	parent, p, err := org.contributionPage(c, "project", "work_order", "task")
	if err != nil {
		return result{}, err
	}
	ctx := c.Request.Context()
	projectID, orderID, taskID := parent.projectID(), parent.orderID(), parent.taskID()
	rows, err := org.queries.ListAttachments(ctx, db.ListAttachmentsParams{
		OrganisationID: org.id, ProjectID: projectID, WorkOrderID: orderID, TaskID: taskID,
		PageOffset: p.Offset, PageLimit: p.Limit,
	})
	if err != nil {
		return result{}, err
	}
	total, err := org.queries.CountAttachments(ctx, db.CountAttachmentsParams{
		OrganisationID: org.id, ProjectID: projectID, WorkOrderID: orderID, TaskID: taskID,
	})
	if err != nil {
		return result{}, err
	}
	items := make([]attachmentView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representAttachment(row.Attachment, parent.parentKey, row.UploaderName))
	}
	return result{status: http.StatusOK, value: page[attachmentView]{p, items, total}}, nil
}

func (s *server) createAttachment(c *gin.Context) (result, error) {
	ctx := c.Request.Context()
	var input attachmentUpload
	var orgID int64
	_, err := s.inOrganisation(c, snapshot, func(c *gin.Context, org *organisationScope) (result, error) {
		if err := org.require("contribute"); err != nil {
			return result{}, err
		}
		if _, err := validateQuery(c, nil); err != nil {
			return result{}, err
		}
		upload, err := readAttachmentUpload(c)
		if err != nil {
			return result{}, err
		}
		input, orgID = upload, org.id
		parent, err := org.resolveParent(ctx, input.parent)
		if err != nil {
			return result{}, err
		}
		return result{}, parent.requireWritable()
	})
	if err != nil {
		return result{}, err
	}
	objectID, err := uuid.NewRandom()
	if err != nil {
		return result{}, err
	}
	key := fmt.Sprintf("attachments/%d/%s", orgID, objectID)
	content, err := input.file.Open()
	if err != nil {
		return result{}, err
	}
	defer content.Close()
	if err := s.objects.Put(ctx, key, input.mediaType, content, input.file.Size); err != nil {
		return result{}, err
	}
	// S3 is outside the command transaction. Recheck access and lifecycle
	// under the shared organisation lock and the parent row lock.
	return s.inOrganisation(c, workWrite, func(_ *gin.Context, org *organisationScope) (result, error) {
		if err := org.require("contribute"); err != nil {
			return result{}, err
		}
		parent, err := org.resolveParent(ctx, input.parent)
		if err != nil {
			return result{}, err
		}
		if err := parent.requireWritable(); err != nil {
			return result{}, err
		}
		at := commandTime()
		a, err := org.queries.CreateAttachment(ctx, db.CreateAttachmentParams{
			OrganisationID: org.id, UploaderMembershipID: org.actor.ID,
			ProjectID: input.parent.projectID(), WorkOrderID: input.parent.orderID(), TaskID: input.parent.taskID(),
			ObjectKey: key, FileName: input.file.Filename, MediaType: input.mediaType, SizeBytes: int32(input.file.Size), CommandTime: at,
		})
		if err != nil {
			return result{}, err
		}
		if err := org.activity(at).recordWithAncestry(ctx, "attachment", a.ID, "created", nil,
			attachmentValues(a, input.parent), parent.ancestry()); err != nil {
			return result{}, err
		}
		uploader, err := org.queries.UserByID(ctx, org.userID)
		if err != nil {
			return result{}, err
		}
		return result{status: http.StatusCreated, value: representAttachment(a, input.parent, uploader.Name),
			location: org.workLocation("attachments", a.ID)}, nil
	})
}

func (org *organisationScope) pathAttachment(c *gin.Context) (db.Attachment, workParent, error) {
	id, err := pathID(c, "attachmentId")
	if err != nil {
		return db.Attachment{}, workParent{}, err
	}
	ctx := c.Request.Context()
	a, err := visible(org.queries.GetAttachment(ctx, db.GetAttachmentParams{OrganisationID: org.id, ID: id}))
	if err != nil {
		return a, workParent{}, err
	}
	parent, err := org.resolveParent(ctx, contributionParent(a.ProjectID, a.WorkOrderID, a.TaskID))
	// The parent reference is immutable, but the contribution can change
	// while this command waits for its parent lock.
	if err == nil && org.workWrite {
		a, err = visible(org.queries.GetAttachment(ctx, db.GetAttachmentParams{OrganisationID: org.id, ID: id}))
	}
	return a, parent, err
}

func (s *server) downloadAttachment(c *gin.Context, org *organisationScope) (result, error) {
	a, _, err := org.pathAttachment(c)
	if err != nil {
		return result{}, err
	}
	if _, err := validateQuery(c, nil); err != nil {
		return result{}, err
	}
	return result{file: &download{a.ObjectKey, a.MediaType, attachmentDisposition(a.FileName), int64(a.SizeBytes)}}, nil
}

func (s *server) deleteAttachment(c *gin.Context, org *organisationScope) (result, error) {
	a, parent, err := org.pathAttachment(c)
	if err != nil {
		return result{}, err
	}
	if a.UploaderMembershipID != org.actor.ID && !org.has("manage_work_orders") {
		return result{}, forbidden.error()
	}
	if _, err := validateQuery(c, nil); err != nil {
		return result{}, err
	}
	if err := parent.requireWritable(); err != nil {
		return result{}, err
	}
	ctx, at := c.Request.Context(), commandTime()
	if err := org.queries.DeleteAttachment(ctx, db.DeleteAttachmentParams{OrganisationID: org.id, ID: a.ID}); err != nil {
		return result{}, err
	}
	if err := org.activity(at).recordWithAncestry(ctx, "attachment", a.ID, "deleted",
		attachmentValues(a, parent.parentKey), nil, parent.ancestry()); err != nil {
		return result{}, err
	}
	if err := jobs.Enqueue(ctx, s.queue, org.tx, jobs.DeleteFile{ObjectKey: a.ObjectKey}); err != nil {
		return result{}, err
	}
	return result{status: http.StatusNoContent}, nil
}

type download struct {
	key, mediaType, disposition string
	expectedSize                int64 // Zero when the database does not track file size.
}

func (s *server) stream(c *gin.Context, file download) error {
	stream, size, err := s.objects.Open(c.Request.Context(), file.key)
	if err != nil {
		s.log.WarnContext(c.Request.Context(), "could not open stored file", "request_id", requestID(c), "route", c.FullPath())
		return unavailable.error()
	}
	defer stream.Close()
	if file.expectedSize != 0 && file.expectedSize != size {
		return internalError.error()
	}
	c.DataFromReader(http.StatusOK, size, file.mediaType, stream, map[string]string{"Content-Disposition": file.disposition})
	if len(c.Errors) > 0 {
		s.log.WarnContext(c.Request.Context(), "download interrupted", "request_id", requestID(c), "route", c.FullPath())
	}
	return nil
}

func attachmentDisposition(name string) string {
	var fallback, encoded strings.Builder
	for _, char := range name {
		if char >= 'a' && char <= 'z' || char >= 'A' && char <= 'Z' || char >= '0' && char <= '9' || strings.ContainsRune(" .-_", char) {
			fallback.WriteRune(char)
		} else {
			fallback.WriteByte('_')
		}
	}
	for i := range len(name) {
		char := name[i]
		if char >= 'a' && char <= 'z' || char >= 'A' && char <= 'Z' || char >= '0' && char <= '9' || strings.ContainsRune("!#$&+-.^_`|~", rune(char)) {
			encoded.WriteByte(char)
		} else {
			const hex = "0123456789ABCDEF"
			encoded.WriteByte('%')
			encoded.WriteByte(hex[char>>4])
			encoded.WriteByte(hex[char&15])
		}
	}
	safe := fallback.String()
	switch strings.Trim(safe, " ") {
	case "", ".", "..":
		safe = "attachment"
	}
	return "attachment; filename=\"" + safe + "\"; filename*=UTF-8''" + encoded.String()
}
