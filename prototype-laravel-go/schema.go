package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"go.laravel.com/db"
	"go.laravel.com/model"
)

type Customer struct {
	ID             int64
	OrganisationID int64
	Name           string
	ContactName    *string
	State          string `db:",default"`
	Version        int    `db:",default"`
	CreatedAt      time.Time
	UpdatedAt      time.Time
}

type Project struct {
	ID             int64
	OrganisationID int64
	CustomerID     int64
	Name           string
	BudgetMinor    int64
	State          string `db:",default"`
	Version        int    `db:",default"`
	CreatedAt      time.Time
	UpdatedAt      time.Time
}

func schemaProbe(ctx context.Context, mode string) error {
	if mode != "model" {
		return db.Transaction(ctx, func(ctx context.Context) error {
			counter := db.Table("work_order_counters").Where("organisation_id", "=", 10)
			trace("request_lock", mode, map[string]any{})
			values, err := counter.LockForUpdate().Pluck[int64](ctx, "last_number")
			if err != nil {
				return err
			}
			if len(values) != 1 {
				return fmt.Errorf("expected one counter, got %v", values)
			}
			trace("acquired_lock", mode, map[string]any{"read": values[0]})
			if mode == "holder" {
				if _, err := os.Stdin.Read(make([]byte, 1)); err != nil {
					return err
				}
			}
			_, err = counter.Update(ctx, db.Values{"last_number": values[0] + 1})
			return err
		})
	}

	stamp := time.Date(2026, 12, 3, 10, 45, 32, 123456000, time.FixedZone("+0530", (5*60+30)*60))
	customer := Customer{OrganisationID: 10, Name: "Prototype customer", CreatedAt: stamp, UpdatedAt: stamp}
	if err := model.Create(ctx, &customer); err != nil {
		return err
	}
	rows, err := model.Query[Customer]().Where("organisation_id", "=", 10).Where("id", "=", customer.ID).Get(ctx)
	if err != nil {
		return err
	}
	want := "2026-12-03T05:15:32.123456Z"
	if customer.ID <= 1<<32 || len(rows) != 1 || rows[0].ID != customer.ID ||
		rows[0].ContactName != nil || rows[0].State != "active" || rows[0].Version != 1 ||
		rows[0].CreatedAt.UTC().Format(time.RFC3339Nano) != want || !rows[0].UpdatedAt.Equal(stamp) {
		return fmt.Errorf("unexpected identity or timestamp readback: %+v", rows)
	}
	trace("identity_and_timestamps", mode, map[string]any{"id": customer.ID, "created_at": want, "nullable_contact": nil})

	project := Project{OrganisationID: 20, CustomerID: customer.ID, Name: "Cross-organisation project", BudgetMinor: 1}
	err = model.Create(ctx, &project)
	if pg, ok := errors.AsType[*pgconn.PgError](err); !ok || pg.Code != "23503" || pg.ConstraintName != "projects_organisation_id_customer_id_fkey" {
		return fmt.Errorf("expected same-organisation FK violation, got %v", err)
	}
	trace("foreign_key_rejected", mode, map[string]any{"sqlstate": "23503", "constraint": "projects_organisation_id_customer_id_fkey"})
	project.OrganisationID = 10
	if err := model.Create(ctx, &project); err != nil {
		return err
	}
	trace("same_organisation_insert", mode, map[string]any{"customer_id": customer.ID, "project_id": project.ID})
	return nil
}
