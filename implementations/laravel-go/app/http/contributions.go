package httpapi

import (
	"math"
	"net/url"
	"strconv"
	"strings"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/auth"
	"go.laravel.com/web"
)

var commentKinds = []string{"work_order", "task"}
var attachmentKinds = []string{"project", "work_order", "task"}

type recordReference struct {
	Type string `json:"type"`
	ID   string `json:"id"`
}

func parentReference(parent work.ContributionParent) recordReference {
	return recordReference{parent.Type, wireID(parent.ID)}
}

type commentView struct {
	versionedView
	Parent recordReference `json:"parent"`
	Author reference       `json:"author"`
	Body   string          `json:"body"`
}

func representComment(parent work.ContributionParent, row models.Comment, name string) commentView {
	return commentView{versioned(row.Versioned), parentReference(parent), reference{wireID(row.AuthorMembershipID), name}, row.Body}
}

type attachmentView struct {
	recordView
	Parent    recordReference `json:"parent"`
	Uploader  reference       `json:"uploader"`
	FileName  string          `json:"fileName"`
	MediaType string          `json:"mediaType"`
	SizeBytes int32           `json:"sizeBytes"`
}

func representAttachment(parent work.ContributionParent, row models.Attachment, name string) attachmentView {
	return attachmentView{record(row.Record), parentReference(parent), reference{wireID(row.UploaderMembershipID), name},
		row.FileName, row.MediaType, row.SizeBytes}
}

func parentPage(r *web.Request, kinds []string) (work.ContributionParent, directory.Page, error) {
	var page directory.Page
	var parent work.ContributionParent
	parentChecks := map[string]queryRule{"parentType": queryChoice(kinds...), "parentId": queryNumber(1, math.MaxInt64)}
	var selected []string
	for raw := range strings.SplitSeq(r.URL.RawQuery, "&") {
		key, _, _ := strings.Cut(raw, "=")
		key, _ = url.PathUnescape(key)
		if _, needed := parentChecks[key]; needed {
			selected = append(selected, raw)
		}
	}
	req := *r.Request
	url := *req.URL
	url.RawQuery = strings.Join(selected, "&")
	req.URL = &url
	fields, err := queryFields(r.WithHTTP(&req), parentChecks)
	if err != nil {
		return parent, page, err
	}
	var missing []fieldError
	for _, key := range []string{"parentType", "parentId"} {
		if fields[key] == "" {
			missing = append(missing, field("query", key, "required"))
		}
	}
	if len(missing) > 0 {
		return parent, page, parameters.with(missing...)
	}
	id, _ := strconv.ParseInt(fields["parentId"], 10, 64)
	parent, err = workScope(r).ContributionParent(r, fields["parentType"], id, false)
	if err != nil {
		return parent, page, err
	}
	page, _, err = pageParameters(r, parentChecks)
	return parent, page, err
}

func listComments(r *web.Request) *web.Response {
	parent, page, err := parentPage(r, commentKinds)
	if err != nil {
		return fail(err)
	}
	rows, total, err := workScope(r).ListComments(r, parent, page)
	if err != nil {
		return fail(err)
	}
	items := mapRows(rows, func(row work.CommentRow) commentView { return representComment(parent, row.Comment, row.AuthorName) })
	return web.JSON(pageView[commentView]{items, page.Offset, page.Limit, total})
}

func createComment(r *web.Request) *web.Response {
	input := jsonBody(r)
	parentInput := input.nested("parent")
	var kind *string
	var id *int64
	if parentInput != nil {
		kind, id = parentInput.choice("type", true, commentKinds...), parentInput.id("id", true)
		if err := parentInput.finish(); err != nil {
			input.fields = append(input.fields, parentInput.fields...)
		}
	} else if len(input.fields) == 0 {
		input.add("parent", "required")
	}
	message := input.multiline("body", true, 4000)
	if err := input.finish(); err != nil {
		return fail(err)
	}
	s := workScope(r)
	parent, err := s.ContributionParent(r, *kind, *id, true)
	if err != nil {
		return fail(err)
	}
	row, err := s.NewCommand().CreateComment(r, parent, *message)
	if err != nil {
		return fail(err)
	}
	return workCreated(r, "comments", row.ID, representComment(parent, row, auth.User[models.User](r).Name))
}

func commentChange(edit bool) web.Handler {
	return func(r *web.Request) *web.Response {
		id, err := pathID(r, "commentId")
		if err != nil {
			return fail(err)
		}
		s := workScope(r)
		row, err := s.Comment(r, id)
		if err != nil {
			return fail(err)
		}
		parent, err := s.CommentParent(r, row, true)
		if err != nil {
			return fail(err)
		}
		// The contribution can change while waiting for its parent lock.
		row, err = s.Comment(r, id)
		if err != nil {
			return fail(err)
		}
		if edit {
			if s.Membership.ID != row.AuthorMembershipID {
				return fail(forbidden.with())
			}
			if err := auth.Authorize(r, s.MayUse(work.Contribute)); err != nil {
				return fail(err)
			}
			return web.Handler(func(r *web.Request) *web.Response {
				input := jsonBody(r)
				version, message := input.version(), input.multiline("body", true, 4000)
				if err := input.finish(); err != nil {
					return fail(err)
				}
				updated, err := s.NewCommand().UpdateComment(r, parent, row, version, *message)
				if err != nil {
					return fail(err)
				}
				return web.JSON(representComment(parent, updated, auth.User[models.User](r).Name))
			}).Through(web.MiddlewareFunc(noQuery), web.MiddlewareFunc(requireJSON))(r)
		}

		if s.Membership.ID != row.AuthorMembershipID {
			if err := auth.Authorize(r, s.MayUse(work.ManageWorkOrders)); err != nil {
				return fail(err)
			}
		}
		version, err := deleteVersion(r)
		if err != nil {
			return fail(err)
		}
		if err := s.NewCommand().DeleteComment(r, parent, row, version); err != nil {
			return fail(err)
		}
		return web.NoContent()
	}
}
