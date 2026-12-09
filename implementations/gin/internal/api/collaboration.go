package api

import (
	"context"
	"net/url"
	"strings"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/gin-gonic/gin"
)

func (s *server) registerCollaborationRoutes(org *gin.RouterGroup) {
	org.GET("/comments", s.organisation(snapshot, s.listComments))
	org.POST("/comments", s.organisation(workWrite, s.createComment))
	org.PATCH("/comments/:commentId", s.organisation(workWrite, s.updateComment))
	org.DELETE("/comments/:commentId", s.organisation(workWrite, s.deleteComment))
	org.GET("/attachments", s.organisation(snapshot, s.listAttachments))
	org.POST("/attachments", s.respond(s.createAttachment))
	org.GET("/attachments/:attachmentId", s.organisation(snapshot, s.downloadAttachment))
	org.DELETE("/attachments/:attachmentId", s.organisation(workWrite, s.deleteAttachment))
	org.GET("/activity-log", s.organisation(snapshot, s.listActivity))
	org.GET("/dashboard", s.organisation(snapshot, s.dashboard))
	org.GET("/notifications", s.organisation(snapshot, s.listNotifications))
	org.PATCH("/notifications", s.organisation(markRead, s.markNotifications))
	org.PATCH("/notifications/:notificationId", s.organisation(markRead, s.markNotifications))
	org.GET("/reports", s.organisation(snapshot, s.listReports))
	org.POST("/reports", s.organisation(workWrite, s.requestReport))
	org.GET("/reports/:reportId", s.organisation(snapshot, s.getReport))
	org.GET("/reports/:reportId/download", s.organisation(snapshot, s.downloadReport))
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
	return typedReference{p.kind, decimalID(p.id)}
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
		return lifecycle.error()
	}
	return nil
}

func (org *organisationScope) resolveParent(ctx context.Context, key parentKey) (workParent, error) {
	parent := workParent{parentKey: key}
	orderID := key.id
	switch key.kind {
	case "project":
		if org.workWrite {
			if _, err := org.queries.LockProject(ctx, db.LockProjectParams{OrganisationID: org.id, ID: key.id}); err != nil {
				return parent, visibleRecord(err)
			}
		}
		project, err := org.visibleProject(ctx, key.id)
		if err != nil {
			return parent, err
		}
		parent.writable = project.Project.State == "active" && project.CustomerState == "active"
		return parent, nil
	case "work_order":
		if org.workWrite {
			if err := org.lockOrder(ctx, key.id); err != nil {
				return parent, err
			}
		}
	case "task":
		if org.workWrite {
			if err := org.lockTaskOrder(ctx, key.id); err != nil {
				return parent, err
			}
		}
		task, err := visible(org.queries.GetWorkTask(ctx, db.GetWorkTaskParams{OrganisationID: org.id, ID: key.id}))
		if err != nil {
			return parent, err
		}
		orderID = task.Task.WorkOrderID
		parent.task = &task.Task
	}
	order, err := org.visibleWorkOrder(ctx, orderID)
	if err != nil {
		return parent, err
	}
	parent.order = order.WorkOrder
	parent.writable = order.ProjectState == "active" && order.CustomerState == "active" &&
		order.WorkOrder.State != "closed" && order.WorkOrder.State != "cancelled"
	return parent, nil
}

func (org *organisationScope) contributionPage(c *gin.Context, types ...string) (workParent, pagination, error) {
	parentFields := map[string]queryRule{"parentId": queryID, "parentType": queryEnum(types...)}
	// Resolve the required parent before inspecting unrelated query values.
	parentParts := make([]string, 0, 2)
	for part := range strings.SplitSeq(c.Request.URL.RawQuery, "&") {
		key, _, _ := strings.Cut(part, "=")
		key, err := url.PathUnescape(key)
		if _, known := parentFields[key]; err == nil && known {
			parentParts = append(parentParts, part)
		}
	}
	parentQuery := *c.Request.URL
	parentQuery.RawQuery = strings.Join(parentParts, "&")
	queryValues, err := validateRawQuery(&parentQuery, parentFields, "parentId", "parentType")
	if err != nil {
		return workParent{}, pagination{}, err
	}
	id, _ := parseID(queryValues.Get("parentId"))
	parent, err := org.resolveParent(c.Request.Context(), parentKey{queryValues.Get("parentType"), id})
	if err != nil {
		return workParent{}, pagination{}, err
	}
	for key, check := range paginationRules() {
		parentFields[key] = check
	}
	queryValues, err = validateQuery(c, parentFields)
	return parent, readPagination(queryValues), err
}
