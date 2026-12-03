package api

import (
	"errors"
	"net/http"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"github.com/TLB-Labs/web-benchmark/implementations/go/internal/store/db"
)

func (s *Server) getOrganisation(r *http.Request, sc scope) (response, error) {
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	org, err := sc.queries.GetOrganisation(r.Context(), sc.organisationID)
	return response{status: 200, body: representOrganisation(org)}, err
}

func (s *Server) updateOrganisation(r *http.Request, sc scope) (response, error) {
	if err := sc.require("update_organisation"); err != nil {
		return response{}, err
	}
	if _, err := query(r, nil); err != nil {
		return response{}, err
	}
	body, err := readBody(r)
	if err != nil {
		return response{}, err
	}
	version := body.version()
	orgName := body.string("name", false, name(120))
	zone := body.string("timeZone", false, s.timeZone)
	body.patchHasChange(orgName != nil || zone != nil)
	if err := body.finish(); err != nil {
		return response{}, err
	}
	ctx := r.Context()
	original, err := sc.queries.GetOrganisation(ctx, sc.organisationID)
	if err != nil {
		return response{}, err
	}
	if original.Version != version {
		return response{}, stale.with()
	}
	nextName, nextZone := original.Name, original.TimeZone
	if orgName != nil {
		nextName = *orgName
	}
	if zone != nil {
		nextZone = *zone
	}
	if nextName == original.Name && nextZone == original.TimeZone {
		return response{status: 200, body: representOrganisation(original)}, nil
	}

	at := s.clock.now()
	updated, err := sc.queries.UpdateOrganisation(ctx, db.UpdateOrganisationParams{
		ID: original.ID, Name: nextName, TimeZone: nextZone, UpdatedAt: at,
	})
	if err != nil {
		return response{}, err
	}
	err = sc.activity(at).record(ctx, "organisation", original.ID, "updated", organisationValues(original), organisationValues(updated))
	return response{status: 200, body: representOrganisation(updated)}, err
}

func missingRecord(err error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return notFound.with()
	}
	return err
}

func uniqueConflict(err error, constraint string, kind problemKind) error {
	var postgres *pgconn.PgError
	if errors.As(err, &postgres) && postgres.Code == "23505" && postgres.ConstraintName == constraint {
		return kind.with()
	}
	return err
}
