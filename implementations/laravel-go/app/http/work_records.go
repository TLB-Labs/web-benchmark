package httpapi

import (
	"math"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/web"
)

func listCustomers(r *web.Request) *web.Response {
	page, query, err := pageParameters(r, map[string]queryRule{"state": queryChoice("active", "archived", "all"), "q": searchQuery})
	if err != nil {
		return fail(err)
	}
	rows, total, err := workScope(r).ListCustomers(r, page, lowerASCII(trimSpaces(query["q"])))
	if err != nil {
		return fail(err)
	}
	return web.JSON(pageView[customerSummary]{mapRows(rows, summariseCustomer), page.Offset, page.Limit, total})
}

func getCustomer(r *web.Request) *web.Response {
	return web.JSON(representCustomer(targets(r).customer))
}

func createCustomer(r *web.Request) *web.Response {
	s := workScope(r)
	customer, _, _, err := customerInput(jsonBody(r), models.Customer{}, true)
	if err != nil {
		return fail(err)
	}
	if err := s.NewCommand().CreateCustomer(r, &customer); err != nil {
		return fail(err)
	}
	if !s.SeesAll() {
		return invisibleCreate()
	}
	return workCreated(r, "customers", customer.ID, representCustomer(customer))
}

func updateCustomer(r *web.Request) *web.Response {
	s := workScope(r)
	current := targets(r).customer
	proposed, version, stateOnly, err := customerInput(jsonBody(r), current, false)
	if err != nil {
		return fail(err)
	}
	if err := s.NewCommand().UpdateCustomer(r, current, proposed, version, stateOnly); err != nil {
		return fail(err)
	}
	row, err := s.Customer(r, current.ID, false)
	if err != nil {
		return fail(err)
	}
	return web.JSON(representCustomer(row))
}

func listProjects(r *web.Request) *web.Response {
	page, query, err := pageParameters(r, map[string]queryRule{"state": queryChoice("active", "archived", "all"),
		"customerId": queryNumber(1, math.MaxInt64)})
	if err != nil {
		return fail(err)
	}
	customerID, _ := strconv.ParseInt(query["customerId"], 10, 64)
	rows, total, err := workScope(r).ListProjects(r, page, customerID)
	if err != nil {
		return fail(err)
	}
	return web.JSON(pageView[projectSummary]{mapRows(rows, summariseProject), page.Offset, page.Limit, total})
}

func getProject(r *web.Request) *web.Response {
	return projectResponse(r, targets(r).project.ID, false)
}

func createProject(r *web.Request) *web.Response {
	s := workScope(r)
	row, _, _, err := projectInput(jsonBody(r), models.Project{}, true)
	if err != nil {
		return fail(err)
	}
	if err := s.NewCommand().CreateProject(r, &row); err != nil {
		return fail(err)
	}
	if !s.SeesAll() {
		return invisibleCreate()
	}
	return projectResponse(r, row.ID, true)
}

func updateProject(r *web.Request) *web.Response {
	current := targets(r).project
	proposed, version, stateOnly, err := projectInput(jsonBody(r), current, false)
	if err != nil {
		return fail(err)
	}
	if err := workScope(r).NewCommand().UpdateProject(r, current, proposed, version, stateOnly); err != nil {
		return fail(err)
	}
	return projectResponse(r, current.ID, false)
}

func projectResponse(r *web.Request, id int64, create bool) *web.Response {
	s := workScope(r)
	row, err := s.ProjectDetail(r, id)
	if err != nil {
		return fail(err)
	}
	view := representProject(row, s.SeesAll())
	if create {
		return workCreated(r, "projects", id, view)
	}
	return web.JSON(view)
}
