package api

import (
	"bytes"
	"errors"
	"io"
	"mime"
	"mime/multipart"
	"net/http"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
)

const (
	maxAttachmentSize = 10_000_000
	maxMultipartSize  = 10_065_536
	multipartMemory   = 256 * 1024
)

var attachmentTooLarge = problemType{413, "attachment_too_large", "Attachment too large", "The file exceeds 10000000 bytes."}

type attachmentUpload struct {
	parent    parentKey
	file      *multipart.FileHeader
	mediaType string
}

func readAttachmentUpload(c *gin.Context) (attachmentUpload, error) {
	var input attachmentUpload
	media, params, err := mime.ParseMediaType(c.GetHeader("Content-Type"))
	if media != "multipart/form-data" {
		return input, unsupportedMedia.error()
	}
	if err != nil || params["boundary"] == "" {
		return input, malformed.error()
	}
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, maxMultipartSize)
	form, err := c.MultipartForm()
	if err != nil {
		var overLimit *http.MaxBytesError
		if errors.As(err, &overLimit) {
			return input, attachmentTooLarge.error()
		}
		return input, malformed.error()
	}

	var fields []fieldIssue
	for key, parts := range form.Value {
		for _, part := range parts {
			if !utf8.ValidString(part) {
				return input, malformed.error()
			}
		}
		switch {
		case len(parts) > 1:
			fields = append(fields, issue("multipart", key, "duplicate"))
		case key != "parentType" && key != "parentId" && key != "file":
			fields = append(fields, issue("multipart", key, "unknown_field"))
		}
	}
	for key, files := range form.File {
		switch {
		case key != "file":
			fields = append(fields, issue("multipart", key, "unknown_field"))
		case len(files)+len(form.Value[key]) > 1:
			fields = append(fields, issue("multipart", key, "duplicate"))
		default:
			input.file = files[0]
		}
	}
	for _, key := range []string{"parentType", "parentId"} {
		if len(form.Value[key]) == 0 {
			fields = append(fields, issue("multipart", key, "required"))
		}
	}
	if input.file == nil && len(form.File["file"]) == 0 {
		fields = append(fields, issue("multipart", "file", "required"))
	}
	if len(fields) > 0 {
		return input, invalidBody.error(fields...)
	}

	input.parent.kind = form.Value["parentType"][0]
	if code := queryEnum("project", "work_order", "task")(input.parent.kind); code != "" {
		fields = append(fields, issue("multipart", "parentType", code))
	}
	id, valid := parseID(form.Value["parentId"][0])
	if !valid {
		fields = append(fields, issue("multipart", "parentId", "invalid_format"))
	}
	input.parent.id = id
	name := input.file.Filename
	switch {
	case !utf8.ValidString(name), strings.ContainsAny(name, "/\\"),
		name == ".", name == "..", strings.ContainsFunc(name, unicode.IsControl):
		fields = append(fields, issue("multipart", "file", "invalid_format"))
	case len(name) == 0 || len(name) > 255 || input.file.Size == 0:
		fields = append(fields, issue("multipart", "file", "out_of_range"))
	}
	if input.file.Size > maxAttachmentSize {
		return input, attachmentTooLarge.error()
	}
	if len(fields) > 0 {
		return input, invalidBody.error(fields...)
	}
	input.mediaType, err = attachmentMediaType(input.file)
	return input, err
}

func attachmentMediaType(file *multipart.FileHeader) (string, error) {
	declaration := file.Header.Values("Content-Type")
	if len(declaration) != 1 {
		return "", unsupportedMedia.error()
	}
	media, params, err := mime.ParseMediaType(declaration[0])
	if err != nil {
		return "", unsupportedMedia.error()
	}
	text := media == "text/plain" || media == "text/csv"
	if len(params) > 0 && !(text && len(params) == 1 && strings.EqualFold(params["charset"], "utf-8")) {
		return "", unsupportedMedia.error()
	}
	stream, err := file.Open()
	if err != nil {
		return "", err
	}
	defer stream.Close()
	var start [8]byte
	n, err := io.ReadFull(stream, start[:])
	if err != nil && !errors.Is(err, io.ErrUnexpectedEOF) {
		return "", err
	}
	var binary string
	switch {
	case bytes.HasPrefix(start[:n], []byte("%PDF-")):
		binary = "application/pdf"
	case bytes.HasPrefix(start[:n], []byte("\xff\xd8\xff")):
		binary = "image/jpeg"
	case bytes.HasPrefix(start[:n], []byte("\x89PNG\r\n\x1a\n")):
		binary = "image/png"
	}
	if binary != media && (binary != "" || !text) {
		return "", unsupportedMedia.error()
	}
	return media, nil
}
