package directory

import (
	"context"

	"github.com/TLB-Labs/web-benchmark/implementations/laravel-go/app/models"
	"go.laravel.com/db"
)

type OrganisationSettings struct {
	Name     string
	Currency string
	TimeZone string
}

func organisationValues(organisation models.Organisation) values {
	return values{"name": organisation.Name, "currency": organisation.Currency, "timeZone": organisation.TimeZone}
}

func UpdateSettings(ctx context.Context, actor Actor, version int32, name, timeZone *string) (models.Organisation, error) {
	id := actor.Membership.OrganisationID
	current, err := Organisation(ctx, id)
	if err != nil {
		return current, err
	}
	if version != current.Version {
		return current, ErrStaleVersion
	}
	after := current
	if name != nil {
		after.Name = *name
	}
	if timeZone != nil {
		after.TimeZone = *timeZone
	}
	if after == current {
		return current, nil
	}

	after.Version++
	after.UpdatedAt = commandTime()
	_, err = db.Table("organisations").Where("id", "=", id).Update(ctx, db.Values{
		"name": after.Name, "time_zone": after.TimeZone, "version": after.Version, "updated_at": after.UpdatedAt,
	})
	if err != nil {
		return after, err
	}
	return after, recordActivity(ctx, actor.Membership.ID, id, after.UpdatedAt, "organisation", "updated",
		id, organisationValues(current), organisationValues(after))
}
