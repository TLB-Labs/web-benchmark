package api

import (
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"

	"github.com/google/uuid"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/jobs"
	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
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
		reference{publicID(a.UploaderMembershipID), uploader}, a.FileName, a.MediaType, a.SizeBytes}
}

func attachmentValues(a db.Attachment, parent parentKey) activityValues {
	return activityValues{"parent": parent.reference(), "uploaderId": publicID(a.UploaderMembershipID),
		"fileName": a.FileName, "mediaType": a.MediaType, "sizeBytes": a.SizeBytes}
}

func (s *Server) listAttachments(r *http.Request, sc scope) (response, error) {
	parent, p, err := sc.contributionPage(r, "project", "work_order", "task")
	if err != nil {
		return response{}, err
	}
	ctx := r.Context()
	projectID, orderID, taskID := parent.projectID(), parent.orderID(), parent.taskID()
	rows, err := sc.queries.ListAttachments(ctx, db.ListAttachmentsParams{
		OrganisationID: sc.organisationID, ProjectID: projectID, WorkOrderID: orderID, TaskID: taskID,
		PageOffset: p.offset, PageLimit: p.limit,
	})
	if err != nil {
		return response{}, err
	}
	total, err := sc.queries.CountAttachments(ctx, db.CountAttachmentsParams{
		OrganisationID: sc.organisationID, ProjectID: projectID, WorkOrderID: orderID, TaskID: taskID,
	})
	if err != nil {
		return response{}, err
	}
	items := make([]attachmentView, 0, len(rows))
	for _, row := range rows {
		items = append(items, representAttachment(row.Attachment, parent.parentKey, row.UploaderName))
	}
	return response{status: http.StatusOK, body: page[attachmentView]{items, p.offset, p.limit, total}}, nil
}

func (s *Server) createAttachment(r *http.Request, actor identity) (response, error) {
	defer func() {
		if r.MultipartForm != nil {
			_ = r.MultipartForm.RemoveAll()
		}
	}()
	ctx := r.Context()
	var input attachmentUpload
	var orgID int64
	_, err := s.inOrganisation(r, actor, readOnly, func(r *http.Request, sc scope) (response, error) {
		if err := sc.require("contribute"); err != nil {
			return response{}, err
		}
		if _, err := query(r, nil); err != nil {
			return response{}, err
		}
		upload, err := readAttachmentUpload(r)
		if err != nil {
			return response{}, err
		}
		input, orgID = upload, sc.organisationID
		parent, err := sc.resolveParent(ctx, input.parent)
		if err != nil {
			return response{}, err
		}
		return response{}, parent.requireWritable()
	})
	if err != nil {
		return response{}, err
	}
	objectID, err := uuid.NewRandom()
	if err != nil {
		return response{}, err
	}
	key := fmt.Sprintf("attachments/%d/%s", orgID, objectID)
	content, err := input.file.Open()
	if err != nil {
		return response{}, err
	}
	defer content.Close()
	if err := s.objects.Put(ctx, key, input.mediaType, content, input.file.Size); err != nil {
		return response{}, err
	}
	// S3 is outside the command transaction. Recheck access and lifecycle
	// under the shared organisation lock and the parent row lock.
	return s.inOrganisation(r, actor, shareOrganisation, func(_ *http.Request, sc scope) (response, error) {
		if err := sc.require("contribute"); err != nil {
			return response{}, err
		}
		parent, err := sc.resolveParent(ctx, input.parent)
		if err != nil {
			return response{}, err
		}
		if err := parent.requireWritable(); err != nil {
			return response{}, err
		}
		at := s.clock.now()
		a, err := sc.queries.CreateAttachment(ctx, db.CreateAttachmentParams{
			OrganisationID: sc.organisationID, UploaderMembershipID: sc.actor.ID,
			ProjectID: input.parent.projectID(), WorkOrderID: input.parent.orderID(), TaskID: input.parent.taskID(),
			ObjectKey: key, FileName: input.file.Filename, MediaType: input.mediaType, SizeBytes: int32(input.file.Size), CommandTime: at,
		})
		if err != nil {
			return response{}, err
		}
		if err := sc.activity(at).recordWithAncestry(ctx, "attachment", a.ID, "created", nil,
			attachmentValues(a, input.parent), parent.ancestry()); err != nil {
			return response{}, err
		}
		uploader, err := sc.queries.GetUser(ctx, sc.userID)
		if err != nil {
			return response{}, err
		}
		return response{status: http.StatusCreated, body: representAttachment(a, input.parent, uploader.Name),
			location: sc.workLocation("attachments", a.ID)}, nil
	})
}

func (sc scope) pathAttachment(r *http.Request) (db.Attachment, workParent, error) {
	id, err := pathID(r, "attachmentId")
	if err != nil {
		return db.Attachment{}, workParent{}, err
	}
	ctx := r.Context()
	a, err := visible(sc.queries.GetAttachment(ctx, db.GetAttachmentParams{OrganisationID: sc.organisationID, ID: id}))
	if err != nil {
		return a, workParent{}, err
	}
	parent, err := sc.resolveParent(ctx, contributionParent(a.ProjectID, a.WorkOrderID, a.TaskID))
	// The parent reference is immutable, but the contribution can change
	// while this command waits for its parent lock.
	if err == nil && sc.workWrite {
		a, err = visible(sc.queries.GetAttachment(ctx, db.GetAttachmentParams{OrganisationID: sc.organisationID, ID: id}))
	}
	return a, parent, err
}

func (s *Server) downloadAttachment(r *http.Request, sc scope) (response, error) {
	a, _, err := sc.pathAttachment(r)
	if err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	return response{file: &download{a.ObjectKey, a.MediaType, attachmentDisposition(a.FileName), int64(a.SizeBytes)}}, nil
}

func (s *Server) deleteAttachment(r *http.Request, sc scope) (response, error) {
	a, parent, err := sc.pathAttachment(r)
	if err != nil {
		return response{}, err
	}
	if a.UploaderMembershipID != sc.actor.ID && !sc.has("manage_work_orders") {
		return response{}, forbidden.with()
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	if err := parent.requireWritable(); err != nil {
		return response{}, err
	}
	ctx, at := r.Context(), s.clock.now()
	if err := sc.queries.DeleteAttachment(ctx, db.DeleteAttachmentParams{OrganisationID: sc.organisationID, ID: a.ID}); err != nil {
		return response{}, err
	}
	if err := sc.activity(at).recordWithAncestry(ctx, "attachment", a.ID, "deleted",
		attachmentValues(a, parent.parentKey), nil, parent.ancestry()); err != nil {
		return response{}, err
	}
	if err := jobs.Enqueue(ctx, s.queue, sc.tx, jobs.DeleteFile{ObjectKey: a.ObjectKey}); err != nil {
		return response{}, err
	}
	return response{status: http.StatusNoContent}, nil
}

type download struct {
	key, mediaType, disposition string
	expectedSize                int64 // Zero when the database does not track file size.
}

func (s *Server) stream(w http.ResponseWriter, r *http.Request, file download) error {
	stream, size, err := s.objects.Open(r.Context(), file.key)
	if err != nil {
		s.log.WarnContext(r.Context(), "could not open stored file", "request_id", requestID(r), "route", r.Pattern)
		return unavailable.with()
	}
	defer stream.Close()
	if file.expectedSize != 0 && file.expectedSize != size {
		return internalError.with()
	}
	w.Header().Set("Content-Type", file.mediaType)
	w.Header().Set("Content-Disposition", file.disposition)
	w.Header().Set("Content-Length", strconv.FormatInt(size, 10))
	w.WriteHeader(http.StatusOK)
	if _, err := io.Copy(w, stream); err != nil {
		s.log.WarnContext(r.Context(), "download interrupted", "request_id", requestID(r), "route", r.Pattern)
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
