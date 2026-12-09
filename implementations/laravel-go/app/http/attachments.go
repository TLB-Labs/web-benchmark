package httpapi

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"io"
	"math"
	"mime"
	"mime/multipart"
	"net/http"
	"os"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/objects"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"github.com/google/uuid"
	"go.laravel.com/auth"
	"go.laravel.com/db"
	"go.laravel.com/web"
)

const maxFileBytes = 10_000_000

var attachmentTooLarge = problemKind{413, "attachment_too_large", "Attachment too large", "The file exceeds 10000000 bytes."}

func listAttachments(r *web.Request) *web.Response {
	parent, page, err := parentPage(r, attachmentKinds)
	if err != nil {
		return fail(err)
	}
	rows, total, err := workScope(r).ListAttachments(r, parent, page)
	if err != nil {
		return fail(err)
	}
	items := mapRows(rows, func(row work.AttachmentRow) attachmentView {
		return representAttachment(parent, row.Attachment, row.UploaderName)
	})
	return web.JSON(pageView[attachmentView]{items, page.Offset, page.Limit, total})
}

type upload struct {
	row        models.Attachment
	parentKind string
	parentID   int64
}

func readUpload(req *http.Request, file *os.File) (upload, error) {
	var result upload
	headers := req.Header.Values("Content-Type")
	if len(headers) != 1 {
		return result, unsupported.with()
	}
	media, _, err := mime.ParseMediaType(headers[0])
	if err != nil && !strings.EqualFold(strings.TrimSpace(strings.Split(headers[0], ";")[0]), "multipart/form-data") {
		return result, unsupported.with()
	}
	if err == nil && media != "multipart/form-data" {
		return result, unsupported.with()
	}
	reader, err := req.MultipartReader()
	if err != nil {
		return result, malformed.with()
	}
	fields := make(map[string]string, 2)
	seen := make(map[string]bool, 3)
	for {
		part, err := reader.NextRawPart()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return result, malformed.with()
		}
		name := part.FormName()
		if seen[name] {
			return result, invalid.with(field("multipart", name, "duplicate"))
		}
		seen[name] = true
		switch name {
		case "parentType", "parentId":
			value, err := io.ReadAll(io.LimitReader(part, 1025))
			if err != nil || !utf8.Valid(value) {
				return result, malformed.with()
			}
			if len(value) > 1024 || part.FileName() != "" {
				return result, invalid.with(field("multipart", name, "invalid_format"))
			}
			fields[name] = string(value)
		case "file":
			if err := readAttachmentFile(file, part, &result.row); err != nil {
				return result, err
			}
		default:
			return result, invalid.with(field("multipart", name, "unknown_field"))
		}
	}

	var issues []fieldError
	for _, name := range []string{"parentType", "parentId", "file"} {
		if !seen[name] {
			issues = append(issues, field("multipart", name, "required"))
		}
	}
	if seen["parentType"] && !slices.Contains(attachmentKinds, fields["parentType"]) {
		issues = append(issues, field("multipart", "parentType", "invalid_value"))
	}
	id, valid := canonicalNumber(fields["parentId"], 1, math.MaxInt64)
	if seen["parentId"] && !valid {
		issues = append(issues, field("multipart", "parentId", "invalid_format"))
	}
	if len(issues) != 0 {
		return result, invalid.with(issues...)
	}
	result.parentKind, result.parentID = fields["parentType"], id
	_, err = file.Seek(0, io.SeekStart)
	return result, err
}

func readAttachmentFile(file *os.File, part *multipart.Part, row *models.Attachment) error {
	name := part.FileName()
	switch {
	case name == "":
		return invalid.with(field("multipart", "file", "required"))
	case len(name) > 255:
		return invalid.with(field("multipart", "file", "out_of_range"))
	case name == "." || name == ".." || strings.ContainsAny(name, "/\\") ||
		!utf8.ValidString(name) || strings.ContainsFunc(name, unicode.IsControl):
		return invalid.with(field("multipart", "file", "invalid_format"))
	}

	types := part.Header.Values("Content-Type")
	if len(types) != 1 {
		return unsupported.with()
	}
	media, params, err := mime.ParseMediaType(types[0])
	if err != nil {
		return unsupported.with()
	}
	if len(params) != 0 && !(len(params) == 1 && strings.EqualFold(params["charset"], "utf-8") &&
		(media == "text/plain" || media == "text/csv")) {
		return unsupported.with()
	}

	reader := bufio.NewReader(part)
	signature, err := reader.Peek(8)
	if err != nil && !errors.Is(err, io.EOF) {
		return malformed.with()
	}
	if len(signature) == 0 {
		return invalid.with(field("multipart", "file", "out_of_range"))
	}
	expected := ""
	switch {
	case bytes.HasPrefix(signature, []byte("%PDF-")):
		expected = "application/pdf"
	case bytes.HasPrefix(signature, []byte{0xff, 0xd8, 0xff}):
		expected = "image/jpeg"
	case bytes.HasPrefix(signature, []byte("\x89PNG\r\n\x1a\n")):
		expected = "image/png"
	}
	if (expected != "" && media != expected) || (expected == "" && media != "text/plain" && media != "text/csv") {
		return unsupported.with()
	}

	size, err := io.Copy(file, io.LimitReader(reader, maxFileBytes+1))
	if err != nil {
		if errors.Is(err, io.ErrUnexpectedEOF) {
			return malformed.with()
		}
		return err
	}
	if size > maxFileBytes {
		return attachmentTooLarge.with()
	}
	row.FileName, row.MediaType, row.SizeBytes = name, media, int32(size)
	return nil
}

func (h Handlers) uploadAttachment(w http.ResponseWriter, req *http.Request) {
	response, err := h.storeAttachment(req)
	if err != nil {
		response = RenderProblem(nil, err)
	}
	for name, values := range response.Header {
		w.Header()[name] = values
	}
	w.WriteHeader(response.Status)
	_, _ = w.Write(response.Body)
}

func (h Handlers) storeAttachment(req *http.Request) (*web.Response, error) {
	// Router.Handle writes after its Laravel middleware completes. The
	// collection permission has been checked in that middleware's snapshot.
	current := req.Context().Value(directoryKey{}).(directoryScope).actor.Membership
	orgID, userID := current.OrganisationID, *current.UserID
	ctx := db.Outside(req.Context())
	file, err := os.CreateTemp("", "attachment-*")
	if err != nil {
		return nil, err
	}
	defer os.Remove(file.Name())
	defer file.Close()
	input, err := readUpload(req, file)
	if err != nil {
		return nil, err
	}

	// Storage I/O takes place outside the write transaction. The snapshot
	// avoids writing bytes for already invisible or read-only parents.
	resolve := func(ctx context.Context, lock bool) (work.Command, work.ContributionParent, error) {
		actor, err := directory.ActiveActor(ctx, orgID, userID)
		if err != nil {
			return work.Command{}, work.ContributionParent{}, err
		}
		if !slices.Contains(actor.Grants, work.Contribute) {
			return work.Command{}, work.ContributionParent{}, forbidden.with()
		}
		s := work.Scope{Actor: actor}
		parent, err := s.ContributionParent(ctx, input.parentKind, input.parentID, lock)
		return s.NewCommand(), parent, err
	}
	err = directory.ReadSnapshot(ctx, func(ctx context.Context) error {
		_, parent, err := resolve(ctx, false)
		if err != nil {
			return err
		}
		return parent.CheckLifecycle(ctx, orgID)
	})
	if err != nil {
		return nil, err
	}
	input.row.ObjectKey = "attachments/" + uuid.NewString()
	if err := h.Objects.Put(ctx, input.row.ObjectKey, input.row.MediaType, int64(input.row.SizeBytes), file); err != nil {
		return nil, err
	}

	var view attachmentView
	err = db.Transaction(ctx, func(ctx context.Context) error {
		if err := directory.ShareOrganisation(ctx, orgID); err != nil {
			return err
		}
		command, parent, err := resolve(ctx, true)
		if err != nil {
			return err
		}
		if err := command.CreateAttachment(ctx, parent, &input.row); err != nil {
			return err
		}
		member, err := directory.FindMembership(ctx, orgID, input.row.UploaderMembershipID)
		if err != nil {
			return err
		}
		view = representAttachment(parent, input.row, *member.Name)
		return nil
	})
	if err != nil {
		return nil, err
	}
	location := "/organisations/" + wireID(orgID) + "/attachments/" + wireID(input.row.ID)
	return web.Created(view).WithHeader("Location", location), nil
}

func (h Handlers) attachmentDownload(r *web.Request) *web.Response {
	row, _, err := attachmentTarget(r, false)
	if err != nil {
		return fail(err)
	}
	if _, err := queryFields(r, nil); err != nil {
		return fail(err)
	}
	return streamObject(r, h.Objects, row.ObjectKey, row.MediaType, attachmentDisposition(row.FileName), int64(row.SizeBytes))
}

func attachmentTarget(r *web.Request, lock bool) (models.Attachment, work.ContributionParent, error) {
	id, err := pathID(r, "attachmentId")
	if err != nil {
		return models.Attachment{}, work.ContributionParent{}, err
	}
	s := workScope(r)
	row, err := s.Attachment(r, id)
	if err != nil {
		return row, work.ContributionParent{}, err
	}
	parent, err := s.AttachmentParent(r, row, lock)
	if err == nil && lock {
		row, err = s.Attachment(r, id)
	}
	return row, parent, err
}

func deleteAttachment(r *web.Request) *web.Response {
	row, parent, err := attachmentTarget(r, true)
	if err != nil {
		return fail(err)
	}
	s := workScope(r)
	if row.UploaderMembershipID != s.Membership.ID {
		if err := auth.Authorize(r, s.MayUse(work.ManageWorkOrders)); err != nil {
			return fail(err)
		}
	}
	if _, err := queryFields(r, nil); err != nil {
		return fail(err)
	}
	if err := s.NewCommand().DeleteAttachment(r, parent, row); err != nil {
		return fail(err)
	}
	return web.NoContent()
}

func attachmentDisposition(name string) string {
	fallback := strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || strings.ContainsRune(" .-_", r) {
			return r
		}
		return '_'
	}, name)
	if trimmed := trimSpaces(fallback); trimmed == "" || trimmed == "." || trimmed == ".." {
		fallback = "attachment"
	}
	const hex = "0123456789ABCDEF"
	var encoded strings.Builder
	for i := range len(name) {
		b := name[i]
		if b >= 'a' && b <= 'z' || b >= 'A' && b <= 'Z' || b >= '0' && b <= '9' || strings.ContainsRune("!#$&+-.^_`|~", rune(b)) {
			encoded.WriteByte(b)
		} else {
			encoded.WriteByte('%')
			encoded.WriteByte(hex[b>>4])
			encoded.WriteByte(hex[b&15])
		}
	}
	return `attachment; filename="` + fallback + `"; filename*=UTF-8''` + encoded.String()
}

func streamObject(ctx context.Context, store *objects.Store, key, media, disposition string, expected int64) *web.Response {
	body, err := store.Get(ctx, key)
	if err != nil {
		return fail(err)
	}
	return web.Stream(func(w io.Writer) error {
		defer body.Close()
		n, err := io.Copy(w, body)
		if err == nil && expected >= 0 && n != expected {
			return io.ErrUnexpectedEOF
		}
		return err
	}).WithHeader("Content-Type", media).WithHeader("Content-Disposition", disposition)
}
