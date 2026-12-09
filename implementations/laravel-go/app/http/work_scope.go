package httpapi

import (
	"context"
	"encoding/json/jsontext"
	json "encoding/json/v2"
	"slices"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/auth"
	"go.laravel.com/web"
)

type workKey struct{}

type workTargets struct {
	customer models.Customer
	project  models.Project
	order    models.WorkOrder
	task     models.Task
}

func targets(r *web.Request) workTargets {
	return r.Value(workKey{}).(workTargets)
}

func workScope(r *web.Request) work.Scope {
	return work.Scope{Actor: scope(r).actor}
}

type workRoute struct {
	target     string
	manage     bool
	transition bool
}

func (route workRoute) Handle(r *web.Request, next web.Next) *web.Response {
	id, err := pathID(r, route.target)
	if err != nil {
		return fail(err)
	}
	s := workScope(r)
	resolved := workTargets{}
	var policy auth.Ability[models.User]
	switch route.target {
	case "customerId":
		resolved.customer, err = s.Customer(r, id, route.manage)
		policy = s.MayUse(work.ManageCustomers)
	case "projectId":
		if route.manage {
			if err := s.LockProjectEdit(r, id); err != nil {
				return fail(err)
			}
		}
		resolved.project, err = s.Project(r, id)
		policy = s.MayUse(work.ManageProjects)
	case "workOrderId":
		if route.manage || route.transition {
			if err := s.LockOrder(r, id); err != nil {
				return fail(err)
			}
		}
		resolved.order, err = s.Order(r, id)
		policy = s.MayManage(resolved.order)
	case "taskId":
		if route.manage || route.transition {
			if err := s.LockTaskOrder(r, id); err != nil {
				return fail(err)
			}
		}
		resolved.task, err = s.Task(r, id)
		if err == nil && (route.manage || route.transition) {
			resolved.order, err = s.Order(r, resolved.task.WorkOrderID)
		}
		policy = s.MayManage(resolved.order)
	}
	if err != nil {
		return fail(err)
	}
	if route.manage {
		if err := auth.Authorize(r, policy); err != nil {
			return fail(err)
		}
	}
	r = r.WithContext(context.WithValue(r, workKey{}, resolved))
	if route.transition {
		return route.readTransition(r, next, s, resolved)
	}
	return next(r)
}

// A declared action selects the policy before any other validation. Use the
// same Laravel strict decode for that selection and the handler's body.
func (route workRoute) readTransition(r *web.Request, next web.Next, s work.Scope, resolved workTargets) *web.Response {
	raw, decodeErr := r.JSON[jsontext.Value]()
	var members map[string]jsontext.Value
	if decodeErr == nil && raw.Kind() == '{' {
		if err := json.Unmarshal(raw, &members); err != nil {
			decodeErr = malformed.with()
		}
	}
	var action string
	if value := members["action"]; value.Kind() == '"' {
		_ = json.Unmarshal(value, &action)
	}
	switch {
	case route.target == "workOrderId" && slices.Contains(work.OrderActions, action):
		if err := auth.Authorize(r, s.MayTransitionOrder(resolved.order, action)); err != nil {
			return fail(err)
		}
	case route.target == "taskId" && slices.Contains(work.TaskActions, action):
		if err := auth.Authorize(r, s.MayTransitionTask(resolved.order, resolved.task, action)); err != nil {
			return fail(err)
		}
	}
	return noQuery(r, func(r *web.Request) *web.Response {
		if !hasJSONMedia(r) {
			return fail(unsupported.with())
		}
		if decodeErr != nil {
			return fail(decodeErr)
		}
		if raw.Kind() != '{' {
			return fail(invalid.with(field("body", "", "invalid_type")))
		}
		return next(withJSONBody(r, &body{ctx: r, members: members}))
	})
}
