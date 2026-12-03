package httpapi

import (
	"errors"
	"net/http"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/work"
	"go.laravel.com/db"
	"go.laravel.com/web"
)

func (h Handlers) today(r *web.Request) (string, error) {
	organisation, err := directory.Organisation(r, scope(r).actor.Membership.OrganisationID)
	if err != nil {
		return "", err
	}
	location := h.TimeZones[organisation.TimeZone]
	if location == nil {
		return "", errors.New("stored organisation time zone is unavailable")
	}
	return h.BusinessNow().In(location).Format(time.DateOnly), nil
}

func (h Handlers) listOrders(r *web.Request) *web.Response {
	page, filter, err := workOrderPage(r)
	if err != nil {
		return fail(err)
	}
	today, err := h.today(r)
	if err != nil {
		return fail(err)
	}
	rows, total, err := workScope(r).ListOrders(r, page, filter, today)
	if err != nil {
		return fail(err)
	}
	items := mapRows(rows, func(row work.OrderRow) orderSummary { return summariseOrder(row, today) })
	return web.JSON(pageView[orderSummary]{items, page.Offset, page.Limit, total})
}

func (h Handlers) getOrder(r *web.Request) *web.Response {
	return h.orderResponse(r, targets(r).order.ID, false, false)
}

func (h Handlers) createOrder(r *web.Request) *web.Response {
	row, _, err := orderInput(jsonBody(r), models.WorkOrder{}, true)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().CreateOrder(r, &row); err != nil {
		return fail(err)
	}
	return h.orderResponse(r, row.ID, true, true)
}

func (h Handlers) updateOrder(r *web.Request) *web.Response {
	current := targets(r).order
	proposed, version, err := orderInput(jsonBody(r), current, false)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().UpdateOrder(r, current, proposed, version); err != nil {
		return fail(err)
	}
	return h.orderResponse(r, current.ID, true, false)
}

func (h Handlers) transitionOrder(r *web.Request) *web.Response {
	order := targets(r).order
	input, err := transitionInput(jsonBody(r), work.OrderActions)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().TransitionOrder(r, order, input); err != nil {
		return fail(err)
	}
	return h.orderResponse(r, order.ID, true, false)
}

func (h Handlers) orderResponse(r *web.Request, id int64, write, create bool) *web.Response {
	row, err := workScope(r).OrderDetail(r, id)
	if err != nil {
		return workLookupProblem(err, write, create)
	}
	today, err := h.today(r)
	if err != nil {
		return fail(err)
	}
	view := representOrder(row, today)
	if create {
		return workCreated(r, "work-orders", id, view)
	}
	return web.JSON(view)
}

func listTasks(r *web.Request) *web.Response {
	page, _, err := pageParameters(r, nil)
	if err != nil {
		return fail(err)
	}
	rows, total, err := workScope(r).ListTasks(r, targets(r).order.ID, page)
	if err != nil {
		return fail(err)
	}
	return web.JSON(pageView[taskView]{mapRows(rows, representTask), page.Offset, page.Limit, total})
}

func getTask(r *web.Request) *web.Response {
	return taskResponse(r, targets(r).task.ID, false, false)
}

func createTask(r *web.Request) *web.Response {
	row, _, _, err := taskInput(jsonBody(r), models.Task{}, true)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().CreateTask(r, targets(r).order, &row); err != nil {
		return fail(err)
	}
	return taskResponse(r, row.ID, true, true)
}

func updateTask(r *web.Request) *web.Response {
	target := targets(r)
	proposed, version, editsDetails, err := taskInput(jsonBody(r), target.task, false)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().UpdateTask(r, target.order, target.task, proposed, version, editsDetails); err != nil {
		return fail(err)
	}
	return taskResponse(r, target.task.ID, true, false)
}

func transitionTask(r *web.Request) *web.Response {
	target := targets(r)
	input, err := transitionInput(jsonBody(r), work.TaskActions)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().TransitionTask(r, target.order, target.task, input); err != nil {
		return fail(err)
	}
	return taskResponse(r, target.task.ID, true, false)
}

func deleteTask(r *web.Request) *web.Response {
	target := targets(r)
	version, err := deleteVersion(r)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().DeleteTask(r, target.order, target.task, version); err != nil {
		return fail(err)
	}
	return web.NoContent()
}

func taskResponse(r *web.Request, id int64, write, create bool) *web.Response {
	row, err := workScope(r).TaskDetail(r, id)
	if err != nil {
		return workLookupProblem(err, write, create)
	}
	view := representTask(row)
	if create {
		return workCreated(r, "tasks", id, view)
	}
	return web.JSON(view)
}

func workCreated(r *web.Request, collection string, id int64, view any) *web.Response {
	orgID := scope(r).actor.Membership.OrganisationID
	location := "/organisations/" + wireID(orgID) + "/" + collection + "/" + wireID(id)
	return web.Created(view).WithHeader("Location", location)
}

func invisibleCreate() *web.Response {
	return web.NoContent().WithStatus(http.StatusCreated)
}

// After a write a scoped lookup can deliberately omit the resulting row.
func workLookupProblem(err error, write, create bool) *web.Response {
	if _, missing := errors.AsType[*db.NotFoundError](err); write && missing {
		if create {
			return invisibleCreate()
		}
		return web.NoContent()
	}
	return fail(err)
}
