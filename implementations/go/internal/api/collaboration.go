package api

import (
	"context"
	"net/http"
	"net/url"
	"strings"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s *Server) registerCollaborationRoutes(mux *http.ServeMux, org string) {
	for _, route := range []struct {
		method, path string
		access       directoryAccess
		handler      func(*http.Request, scope) (response, error)
	}{
		{"GET", "/comments", readOnly, s.listComments},
		{"POST", "/comments", shareOrganisation, s.createComment},
		{"PATCH", "/comments/{commentId}", shareOrganisation, s.updateComment},
		{"DELETE", "/comments/{commentId}", shareOrganisation, s.deleteComment},
		{"GET", "/attachments", readOnly, s.listAttachments},
		{"GET", "/attachments/{attachmentId}", readOnly, s.downloadAttachment},
		{"DELETE", "/attachments/{attachmentId}", shareOrganisation, s.deleteAttachment},
		{"GET", "/activity-log", readOnly, s.listActivity},
		{"GET", "/dashboard", readOnly, s.dashboard},
		{"GET", "/notifications", readOnly, s.listNotifications},
		{"PATCH", "/notifications", markRead, s.markNotifications},
		{"PATCH", "/notifications/{notificationId}", markRead, s.markNotifications},
		{"GET", "/reports", readOnly, s.listReports},
		{"POST", "/reports", shareOrganisation, s.requestReport},
		{"GET", "/reports/{reportId}", readOnly, s.getReport},
		{"GET", "/reports/{reportId}/download", readOnly, s.downloadReport},
	} {
		mux.HandleFunc(route.method+" "+org+route.path, s.serve(s.organisation(route.access, route.handler)))
	}
	mux.HandleFunc("POST "+org+"/attachments", s.serve(s.authenticated(s.createAttachment)))
}

type typedReference struct {
	Type string `json:"type"`
	ID   string `json:"id"`
}

type parentKey struct {
	kind string
	id   int64
}

func (p parentKey) reference() typedReference {
	return typedReference{p.kind, publicID(p.id)}
}

func (p parentKey) projectID() *int64 {
	if p.kind == "project" {
		return &p.id
	}
	return nil
}

func (p parentKey) orderID() *int64 {
	if p.kind == "work_order" {
		return &p.id
	}
	return nil
}

func (p parentKey) taskID() *int64 {
	if p.kind == "task" {
		return &p.id
	}
	return nil
}

func contributionParent(projectID, orderID, taskID *int64) parentKey {
	switch {
	case projectID != nil:
		return parentKey{"project", *projectID}
	case taskID != nil:
		return parentKey{"task", *taskID}
	default:
		return parentKey{"work_order", *orderID}
	}
}

type workParent struct {
	parentKey
	writable bool
	order    db.WorkOrder
	task     *db.Task
}

func (p workParent) ancestry() *activityAncestry {
	return &activityAncestry{p.kind, p.id, p.order.ID}
}

func (p workParent) requireWritable() error {
	if !p.writable {
		return lifecycle.with()
	}
	return nil
}

func (sc scope) resolveParent(ctx context.Context, key parentKey) (workParent, error) {
	parent := workParent{parentKey: key}
	orderID := key.id
	switch key.kind {
	case "project":
		if sc.workWrite {
			if _, err := visible(sc.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: sc.organisationID, ID: key.id})); err != nil {
				return parent, err
			}
		}
		project, err := sc.visibleProject(ctx, key.id)
		if err != nil {
			return parent, err
		}
		parent.writable = project.Project.State == "active" && project.CustomerState == "active"
		return parent, nil
	case "work_order":
		if sc.workWrite {
			if err := sc.lockOrder(ctx, key.id); err != nil {
				return parent, err
			}
		}
	case "task":
		if sc.workWrite {
			if err := sc.lockTaskOrder(ctx, key.id); err != nil {
				return parent, err
			}
		}
		task, err := visible(sc.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: sc.organisationID, ID: key.id}))
		if err != nil {
			return parent, err
		}
		orderID = task.Task.WorkOrderID
		parent.task = &task.Task
	}
	order, err := sc.visibleWorkOrder(ctx, orderID)
	if err != nil {
		return parent, err
	}
	parent.order = order.WorkOrder
	parent.writable = order.ProjectState == "active" && order.CustomerState == "active" &&
		order.WorkOrder.State != "closed" && order.WorkOrder.State != "cancelled"
	return parent, nil
}

func (sc scope) contributionPage(r *http.Request, types ...string) (workParent, paging, error) {
	parentFields := map[string]queryCheck{"parentId": queryID, "parentType": queryEnum(types...)}
	// Resolve the required parent before inspecting unrelated query values.
	parentParts := make([]string, 0, 2)
	for part := range strings.SplitSeq(r.URL.RawQuery, "&") {
		key, _, _ := strings.Cut(part, "=")
		key, err := url.PathUnescape(key)
		if _, known := parentFields[key]; err == nil && known {
			parentParts = append(parentParts, part)
		}
	}
	parentQuery := *r.URL
	parentQuery.RawQuery = strings.Join(parentParts, "&")
	parentRequest := r.WithContext(r.Context())
	parentRequest.URL = &parentQuery
	values, err := query(parentRequest, parentFields, "parentId", "parentType")
	if err != nil {
		return workParent{}, paging{}, err
	}
	id, _ := parseID(values["parentId"])
	parent, err := sc.resolveParent(r.Context(), parentKey{values["parentType"], id})
	if err != nil {
		return workParent{}, paging{}, err
	}
	for key, check := range pagingFields() {
		parentFields[key] = check
	}
	values, err = query(r, parentFields)
	return parent, pageParameters(values), err
}
