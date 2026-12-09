package work

import (
	"context"
	"reflect"
	"strconv"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/directory"
	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

func (c Command) CreateCustomer(ctx context.Context, row *models.Customer) error {
	row.OrganisationID, row.State, row.Versioned = c.orgID(), "active", c.created()
	if err := model.Create(ctx, row); err != nil {
		return err
	}
	return c.activity(ctx, directory.Activity{Type: "customer", Action: "created", ID: row.ID, After: customerValues(*row)})
}

func (c Command) UpdateCustomer(ctx context.Context, previous, proposed models.Customer, version int32, stateOnly bool) error {
	if err := checkVersion(previous.Versioned, version); err != nil {
		return err
	}
	if stateOnly && previous.State == proposed.State {
		return nil
	}
	if previous.State == "archived" && proposed.State != "active" {
		return directory.ErrLifecycle
	}
	if proposed.State == "archived" {
		active, err := inOrganisation("projects", c.orgID()).WhereEq("customer_id", previous.ID).
			WhereNe("state", "archived").Exists(ctx)
		if err != nil {
			return err
		}
		if active {
			return directory.ErrLifecycle
		}
	}
	before, after := customerValues(previous), customerValues(proposed)
	if reflect.DeepEqual(before, after) {
		return nil
	}
	err := c.advance(ctx, "customers", previous.Versioned, db.Values{
		"name": proposed.Name, "contact_name": proposed.ContactName, "email": proposed.Email,
		"phone": proposed.Phone, "postal_address": proposed.PostalAddress, "notes": proposed.Notes, "state": proposed.State,
	})
	if err != nil {
		return err
	}
	return c.activity(ctx, directory.Activity{Type: "customer", ID: previous.ID,
		Action: archiveAction(previous.State, proposed.State), Before: before, After: after})
}

func (c Command) CreateProject(ctx context.Context, row *models.Project) error {
	customer, err := c.customers().WhereEq("customers.id", row.CustomerID).SharedLock().First[models.Customer](ctx)
	if err != nil {
		return err
	}
	if customer.State == "archived" {
		return directory.ErrLifecycle
	}
	row.OrganisationID, row.State, row.Versioned = c.orgID(), "active", c.created()
	if err := model.Create(ctx, row); err != nil {
		return err
	}
	return c.activity(ctx, directory.Activity{Type: "project", Action: "created", ID: row.ID, After: projectValues(*row)})
}

func (c Command) UpdateProject(ctx context.Context, previous, proposed models.Project, version int32, stateOnly bool) error {
	if err := checkVersion(previous.Versioned, version); err != nil {
		return err
	}
	if stateOnly && previous.State == proposed.State {
		return nil
	}
	project := previous // The route resolved it after locking the customer and project.
	customer, err := c.customer(ctx, project.CustomerID)
	if err != nil {
		return err
	}
	if customer.State == "archived" || (project.State == "archived" && proposed.State != "active") {
		return directory.ErrLifecycle
	}
	if proposed.State == "archived" {
		unfinished, err := projectOrders(c.orgID(), project.ID).
			WhereNotIn("work_orders.state", []string{"closed", "cancelled"}).Exists(ctx)
		if err != nil {
			return err
		}
		if unfinished {
			return directory.ErrLifecycle
		}
	}
	if proposed.BudgetMinor < project.BudgetMinor {
		budget := project
		budget.BudgetMinor = proposed.BudgetMinor
		if err := checkBudget(ctx, budget, 0); err != nil {
			return err
		}
	}
	before, after := projectValues(previous), projectValues(proposed)
	if reflect.DeepEqual(before, after) {
		return nil
	}
	err = c.advance(ctx, "projects", previous.Versioned, db.Values{
		"name": proposed.Name, "description": proposed.Description, "budget_minor": proposed.BudgetMinor,
		"state": proposed.State,
	})
	if err != nil {
		return err
	}
	return c.activity(ctx, directory.Activity{Type: "project", ID: previous.ID,
		Action: archiveAction(previous.State, proposed.State), Before: before, After: after})
}

func archiveAction(before, after string) string {
	switch {
	case before == after:
		return "updated"
	case after == "archived":
		return "archived"
	default:
		return "restored"
	}
}

func customerValues(row models.Customer) map[string]any {
	return map[string]any{
		"name": row.Name, "contactName": row.ContactName, "email": row.Email,
		"phone": row.Phone, "postalAddress": row.PostalAddress, "notes": row.Notes, "state": row.State,
	}
}

func projectValues(row models.Project) map[string]any {
	return map[string]any{
		"name": row.Name, "description": row.Description, "customerId": strconv.FormatInt(row.CustomerID, 10),
		"budgetMinor": strconv.FormatInt(row.BudgetMinor, 10), "state": row.State,
	}
}
